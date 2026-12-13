"""Pytest configuration for the pasta suite: put the whole run in *test mode*.

Test mode (`src.pagetypes._registry.set_test_mode`) puts the hand-authored `test-*` fixtures
(`src.testtypes`) in place of the PRODUCTION page types, which become off-limits: they do not
resolve (`get_page_type`), are not listed (`registered_pagetypes` - hence the
`describePageType` listing and doc-gen enumeration), and a page of one cannot be created. Any
attempt raises `ProductionTypeInTestError`, steering the author to exercise new capabilities on a
fixture instead - always preferring an existing one. Entering the mode empties `REGISTRY` itself,
so a test cannot depend on a production type by reading the map directly either.

The flag is set here at import, ahead of collection, because a test module resolves the fixture page
types it works on at module level. Nothing restores it: the flag lives for the process, and the
process is the run. A test that needs the production types asks for the `production_mode` fixture
below.
"""

import errno
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import IO, Self, override

import pytest

# The run writes no bytecode, set ahead of the imports below so the modules they load are covered.
sys.dont_write_bytecode = True

from src.event_cache import set_cache_disabled
from src.pagetypes._registry import set_test_mode

set_test_mode(True)
# A test that exercises the event cache asks for the `event_cache` fixture below.
set_cache_disabled(True)


@pytest.fixture
def production_mode():
    """Leave test mode for one test, so it sees the production registry a live server serves.
    Restored afterwards so the setting does not leak into the rest of the suite."""
    set_test_mode(False)
    yield
    set_test_mode(True)


@pytest.fixture
def event_cache(monkeypatch):
    """Turn the event cache on for one test, which is disabled for the rest of the run, on a fresh
    cache so its entries cannot reach another test. Returns that cache, and disables the cache
    again afterwards."""
    from src import server
    from src.event_cache import EventCache

    monkeypatch.setattr(server, "page_events", EventCache())
    set_cache_disabled(False)
    yield server.page_events
    set_cache_disabled(True)


@pytest.fixture
def invalid_declarations(monkeypatch):
    """Leave the page-type registry in the state a half-finished edit leaves it in: a field setter
    whose target field has been deleted, which is what `validate_pagetype_setter_descriptions`
    rejects. Patches `registered_pagetypes` rather than the gates themselves, so a gate under test
    runs the real validator over a genuinely invalid registry. Returns the error text it must
    surface."""
    from src.pagetypes import _registry
    from src.pagetypes.core.commands import set_scalar_cmd
    from src.pagetypes.core.fields import SectionSpec, _scalar
    from src.pagetypes.core.pagetype import PageType
    from src.pagetypes.core.specs import FSMSpec

    orphan = PageType(
        tag="xtest-orphan-setter", name="Orphan setter", description="ad-hoc",
        sections=(SectionSpec("report", "Report", (_scalar("component", description="x"),)),),
        commands=(set_scalar_cmd("report", "platform"),),
        fsm=FSMSpec(name="XOrphan", initial="open", states=("open",)),
    )
    monkeypatch.setattr(_registry, "registered_pagetypes", lambda: {orphan.tag: orphan})
    return "field setter 'setPlatform' targets unknown field 'report.platform'"


@pytest.fixture
def failed_reload():
    """Record a failed hot reload the way the dev server does, and clear it afterwards. Returns the
    summary the refusals must quote."""
    from src.live_sockets import set_reload_failure
    summary = "ImportError: cannot import name 'DECOMPOSITION' from 'src.pagetypes._stage_guidance'"
    set_reload_failure(summary)
    yield summary
    set_reload_failure(None)


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.INFO)
        self.lines: list[str] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def fastmcp_lines():
    """What FastMCP's own logger prints at its default level; it does not propagate to caplog."""
    collect = _Collect()
    fastmcp_logger = logging.getLogger("fastmcp")
    fastmcp_logger.addHandler(collect)
    yield collect.lines
    fastmcp_logger.removeHandler(collect)


class _FileOnAFullDisk:
    """A file opened for writing on a full disk: the open succeeds, the write is refused."""

    def __init__(self, handle: IO[str]) -> None:
        self._handle: IO[str] = handle

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._handle.close()

    def write(self, _text: str) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


@pytest.fixture
def disk_full(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Returns a function that fills the disk: from then on, writing the temp copy a workspace file
    is saved through fails the way a full disk does, with ENOSPC. Reads and log appends still work."""
    from src import store

    def fill() -> None:
        def open_on_a_full_disk(file: Path, mode: str = "r", encoding: str | None = None) -> IO[str] | _FileOnAFullDisk:
            handle = open(file, mode, encoding=encoding)
            return _FileOnAFullDisk(handle) if "w" in mode and ".tmp-" in file.name else handle

        monkeypatch.setattr(store, "open", open_on_a_full_disk, raising=False)

    return fill
