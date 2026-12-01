"""The category of a page's status - To do, In progress or Ended - for the web UI's listings, read
from its page type's declared terminal statuses. Pure."""

from __future__ import annotations

import functools
from collections.abc import Mapping
from types import MappingProxyType

from .pagetypes.core.pagetype import PageType
from .pagetypes.core.specs import FSMSpec

TODO = "todo"
IN_PROGRESS = "progress"
ENDED = "ended"
# The order of the status groups, the board's columns and its counts.
CATEGORY_ORDER: tuple[str, ...] = (TODO, IN_PROGRESS, ENDED)
CATEGORY_LABELS: dict[str, str] = {TODO: "To do", IN_PROGRESS: "In progress", ENDED: "Ended"}


@functools.cache
def status_categories(fsm: FSMSpec) -> Mapping[str, str]:
    """Every status of `fsm` mapped to its category: Ended when the type declares it terminal
    (fsm.terminal_states), else To do for the initial status, else In progress. Read off the
    declaration, never inferred from the transitions.

    Cached by the spec's value, which is frozen and hashable, so a reloaded spec is a new key."""
    return MappingProxyType({
        status: ENDED if status in fsm.terminal_states else TODO if status == fsm.initial else IN_PROGRESS
        for status in fsm.states})


def category_of(page_type: PageType | None, status: str) -> str:
    """The category of `status` on `page_type`: In progress for an unregistered type or a status its
    FSM does not declare."""
    if page_type is None:
        return IN_PROGRESS
    return status_categories(page_type.fsm).get(status, IN_PROGRESS)


def has_lifecycle(page_type: PageType | None) -> bool:
    """Whether any status of the type is In progress: pages that move through work, rather than
    reference pages that are only started and ended. An unregistered type counts as having one."""
    return page_type is None or IN_PROGRESS in status_categories(page_type.fsm).values()
