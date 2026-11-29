"""The category of a page's status - To do, In progress or Ended - for the web UI's listings, derived
from its page type's FSM with nothing declared per status. Pure."""

from __future__ import annotations

import functools
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from .pagetypes.core.pagetype import PageType
from .pagetypes.core.specs import FSMSpec

TODO = "todo"
IN_PROGRESS = "progress"
ENDED = "ended"
# The order of the status groups, the board's columns and its counts.
CATEGORY_ORDER: tuple[str, ...] = (TODO, IN_PROGRESS, ENDED)
CATEGORY_LABELS: dict[str, str] = {TODO: "To do", IN_PROGRESS: "In progress", ENDED: "Ended"}


def _reachable(start: Iterable[str], edges: Mapping[str, set[str]], avoid: str | None = None) -> set[str]:
    """Every status reached from `start` along `edges`, never entering `avoid`."""
    seen: set[str] = set()
    pending = [status for status in start if status != avoid]
    while pending:
        status = pending.pop()
        if status in seen:
            continue
        seen.add(status)
        pending.extend(dest for dest in edges.get(status, ()) if dest != avoid and dest not in seen)
    return seen


@functools.cache
def status_categories(fsm: FSMSpec) -> Mapping[str, str]:
    """Every status of `fsm` mapped to its category. A status with no way out is Ended, the initial one
    included; any other initial status is To do. A status whose every way out leads back to a status
    before it is Ended too - before it meaning reachable from the initial status without passing
    through it, and able to reach it again. Any other status is In progress. A transition back to the
    same status is no way out.

    Cached by the spec's value, which is frozen and hashable, so a reloaded spec is a new key."""
    forward: dict[str, set[str]] = {}
    backward: dict[str, set[str]] = {}
    for _event, source, dest, _agency in fsm.transitions:
        if source != dest:
            forward.setdefault(source, set()).add(dest)
            backward.setdefault(dest, set()).add(source)
    categories: dict[str, str] = {}
    for status in fsm.states:
        exits = forward.get(status, set())
        if not exits:
            categories[status] = ENDED
        elif status == fsm.initial:
            categories[status] = TODO
        else:
            before = (_reachable([fsm.initial], forward, avoid=status)
                      & _reachable(backward.get(status, ()), backward))
            categories[status] = ENDED if exits <= before else IN_PROGRESS
    return MappingProxyType(categories)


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
