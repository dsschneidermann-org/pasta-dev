"""The vocabulary the page types are written in.

The kind constants, and the frozen spec dataclasses that depend on neither a field
nor a page type.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from textwrap import dedent
from typing import Any


# --- Command kinds -----------------------------------------------------------
SET_SCALAR = "set_scalar"
SET_PROSE = "set_prose"
ADD_ELEMENT = "add_element"                  # append to a `list` field, or positioned insert (index + precedingId)
SET_ELEMENT_FIELD = "set_element_field"
REMOVE_ELEMENT = "remove_element"
ELEMENT_TRANSITION = "element_transition"   # fire a list element's own FSM (todo->done, ...)
ADD_BLOCK = "add_block"                      # append to a `blocks` field, or positioned insert (index + precedingId)
REMOVE_BLOCK = "remove_block"
REORDER_ELEMENT = "reorder_element"          # move one element to an anchored position in a `list` field
REORDER_BLOCK = "reorder_block"              # move one block to an anchored position in a `blocks` field
TRANSITION = "transition"
COMPOUND = "compound"
ADD_LINK = "add_link"                        # append a typed edge to Page.links (the universal authoring link)
SET_TITLE = "set_title"                      # set Page.title (the universal rename alias for renamePage)

# --- Field kinds -------------------------------------------------------------
SCALAR = "scalar"
PROSE = "prose"
LIST = "list"
BLOCKS = "blocks"                            # ordered typed blocks (paragraph/heading/code/list/table/quote/...)

# --- Element headings --------------------------------------------------------
# The element field names that title their element, in precedence order. A heading is DECLARED,
# never inferred from what an author typed: a list field naming one of these renders every one of
# its elements with a heading, and a field naming neither renders none of them with one, so an
# element's shape is a property of its type rather than of its values.
TITLE_ELEMENT_FIELDS = ("title", "name")

# --- Inline-run content shapes (for `blocks` fields) -------------------------
# The rich text inside a block is an ordered array of **inline runs**. An `ArgSpec` may
# declare which inline shape its (array) value must satisfy so the command layer can
# structurally validate it before anything is written. A "run" is one of:
#   - a plain string                                    - literal text;
#   - {"text": str, "bold"?: bool, "italic"?: bool, "href"?: str} - marked/linked text;
#   - {"code": str}                                     - an inline code span;
#   - {"ref": "<pageId>"}                               - a page reference (label render-derived).
# Markdown syntax inside a text run is rejected - emphasis is expressed with a structured run.
INLINE_RUNS = "inline_runs"            # value: [run, ...]                       (a paragraph/heading body)
INLINE_RUN_LISTS = "inline_run_lists"  # value: [[run, ...], ...]                (list items / quote paragraphs / table header cells)
INLINE_RUN_GRID = "inline_run_grid"    # value: [[[run, ...], ...], ...]         (table rows of cells)
TABLE_ALIGN = "table_align"            # value: ["left"|"center"|"right"|None, ...]
# A LIST add's create-with-content argument: the blocks an element is created holding, so making
# an element and filling it is one command and a batch never names an id it has not committed.
BLOCK_ARRAY = "block_array"            # value: [{"kind": <kind>, ...that kind's body args}, ...]

_ALIGN_VALUES = ("left", "center", "right", None)
# Markdown emphasis/link tokens rejected inside a plain-text run. Kept deliberately narrow
# (bold/link markers) so ordinary prose containing a lone `*` or `_` or even a file with
# double '__' is not falsely rejected. Backticks are judged separately, since single balanced
# ones are literal text.
_MARKDOWN_TOKENS = ("**", "](")


# --- Spec dataclasses --------------------------------------------------------
@dataclass(frozen=True)
class FSMSpec:
    """A page's status FSM: its status set and initial status ONLY.

    The transition table is NOT stored here - it is DERIVED from the page type's transition/compound
    commands by `_status_transitions(page_type)`, where each such command declares its source status(es)
    via `legal_in=` and its destination via `dest=`. So a status edge lives in exactly one place (the
    command), and `legal_in` is the uniform "where is this command legal" declaration across every
    command kind. (Element lifecycles are a separate concept - see `ElementFSMSpec`.)

    `terminal_states` names statuses in which the work is finished. While a page sits in one, `legal_commands`
    locks every authoring command (describeMutations reports them unavailable; mutatePageBatch rejects
    them) - but any remaining status transitions stay legal, so a terminal status can still offer, e.g., a
    `reopen` edge. This is an explicit declaration, NOT inferred from a status merely lacking outgoing
    transitions: only statuses listed here are authoring-locked. An authoring command can opt out by naming
    the terminal status in `legal_in`. The same declaration decides which statuses the web UI shows as
    Ended, so every finished status is listed, one that keeps a `reopen` edge included; a status with no
    way out must be listed, which loading the page types checks.

    `status_guidance` is the per-status stage instruction: what a page in that status is for and
    what the work in it consists of. It is a tuple of `(status, text)` pairs, not a mapping, which
    keeps the spec hashable and comparable by value. Leaving a status undeclared is the normal
    case. Guidance reaches only the page it is declared on: next_actions emits it for the focused
    page, so a parent never carries a child's, even in a status that waits on the child. A pinned
    child type therefore declares none on its initial status - the parent's createPage creates the
    child there and answers with the parent's guidance - and loading the page types rejects one that
    does (validate_pinned_child_guidance).

    `machine` and `machine_error` are filled in by the owning page type, which builds the machine
    as it is declared (see `PageType.__post_init__`). Being set after construction, they take no
    part in the spec's identity.
    """
    name: str
    initial: str
    states: tuple[str, ...]
    transitions: tuple[tuple[str, str, str, str], ...] = ()
    terminal_states: tuple[str, ...] = ()
    status_guidance: tuple[tuple[str, str], ...] = ()
    # the built StateMachine subclass, or the definition error that stopped it (never both)
    machine: Any = field(default=None, init=False, compare=False, repr=False)
    machine_error: Exception | None = field(default=None, init=False, compare=False, repr=False)

    def __post_init__(self):
        # Setup only: normalize each guidance text as authored (dedent a
        # newline-stripped block, then rstrip). The status names are checked by
        # validate_fsm_spec, not here.
        normalized = tuple((status, dedent(text.strip("\n")).rstrip())
                           for status, text in self.status_guidance)
        object.__setattr__(self, "status_guidance", normalized)


def status_guidance(self: FSMSpec, status: str) -> str | None:
    """The stage instruction for `status`, or None when the type declares none for it."""
    for name, text in self.status_guidance:
        if name == status:
            return text
    return None


@dataclass(frozen=True)
class ElementFSMSpec:
    """A list element's own tiny lifecycle (a step's todo/done, a case's pending/passed/failed, ...).

    Unlike a page's status FSM, an element FSM keeps its own transition table: an `element_transition`
    command only names the `event` it fires (its `legal_in` is the PAGE status lock, not the element
    source state), so there is nothing to derive from and no duplication to remove - this table is the
    single source of truth.

    For an element rendered as a task checkbox, `checkmark_done` names the state shown as a checked box
    `[x]`; the FSM's `initial` state is then the unchecked box `[ ]`, and every other state - and every
    element FSM that leaves this None - renders with no box.

    `machine` and `machine_error` are filled in by a page type that declares this spec on one of its
    list fields (see `PageType.__post_init__`). Being set after construction, they take no part in
    the spec's identity, so one spec declared by several page types stays a single value.
    """
    name: str
    initial: str
    states: tuple[str, ...]
    # (event, source, dest, agency)
    transitions: tuple[tuple[str, str, str, str], ...]
    checkmark_done: str | None = None
    # the built StateMachine subclass, or the definition error that stopped it (never both)
    machine: Any = field(default=None, init=False, compare=False, repr=False)
    machine_error: Exception | None = field(default=None, init=False, compare=False, repr=False)


@dataclass(frozen=True)
class RefCheck:
    """A cross-page integrity precondition: `arg` must name an existing element id.

    Evaluated in the store (which can see other pages). `scope="parent"` means the id must
    be an element in `section.field` of this page's parent. A dangling id aborts the commit.
    """
    arg: str
    scope: str                                  # "parent"
    section: str
    field: str


@dataclass(frozen=True)
class ChildStateGuard:
    """A cross-page transition guard over the status of a page's children, evaluated in the store.

    It holds when the page has at least one non-archived child of type `child_type` and every such
    child passes, in one of two forms:
    - element form (`section`/`field` given): every element in that list field must have a status
      in `allowed`;
    - page form (`section`/`field` omitted): the child page's own status must be in `allowed`.
    An archived child is history and is not counted, and with no live child of the type the guard
    fails rather than passing over nothing. `allowed` is the set of statuses that satisfy the guard
    - usually one, but more than one lets a guard treat several as equivalent (e.g. a step counts as
    addressed when done or skipped). Otherwise the transition is rejected with `message`.
    """
    child_type: str
    allowed: tuple[str, ...]
    message: str
    section: str | None = None                  # element form; omit for the page-status form
    field: str | None = None


@dataclass(frozen=True)
class ParentStateGuard:
    """A cross-page transition guard over the status of a page's PARENT, evaluated in the store.

    The parent page's own status must be one of `required_statuses`, otherwise the transition is
    rejected with `message`. The mirror image of `ChildStateGuard` (which looks down at children):
    this looks up at the parent - it holds this one transition and hides nothing; a page that must
    wait for its parent before its stage starts uses a ParentHold. Only enforced when the page
    actually has a parent of `parent_type`; a page with no parent, or a parent of another type, is
    unconstrained.
    """
    parent_type: str
    required_statuses: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class ParentHold:
    """A transition guard that keeps a page waiting for its parent, evaluated in the store.

    While the page's parent is not in one of `required_statuses`, the page is on hold in the status
    this transition leaves: the transition is refused with `message`, and none of that status's
    fields are offered, in `do` or `available`. Other transitions out of the status, such as
    abandon, stay available. Like ParentStateGuard it only constrains a page under a parent of
    `parent_type`; a page with no parent, or a parent of another type, is not held.
    """
    parent_type: str
    required_statuses: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class LinkGuard:
    """A cross-page transition guard over the page's own outgoing links, evaluated in the store.

    It holds when the page has at least one link with `role` to a non-archived page of type
    `target_type`. A link to an archived page or to a page of another type is not counted, so a
    link whose target was dropped does not pass. Otherwise the transition is rejected with
    `message`.
    """
    role: str
    target_type: str
    message: str


@dataclass(frozen=True)
class AutoChildSpec:
    """A page auto-created as a pinned, protected child when a page of the declaring type is made.

    `type` is the child page-type tag. Being an auto-child is what makes a page 'pinned' - it cannot
    be reparented, reordered, or archived/unarchived on its own (the store enforces this). The fact
    lives here, on the parent type, and is never stored as a field on the child Page. The child
    type's initial status carries no stage or workspace guidance (validate_pinned_child_guidance).
    """
    type: str


@dataclass(frozen=True)
class WorkspaceGuidanceSpec:
    """A per-workspace, mutable guidance text a page type surfaces at some of its statuses.

    `field` names the text and keys its stored value; it must be non-empty. `guidance_for` is a
    non-empty set of the declaring type's own statuses at which the text shows, tested by
    membership. `description`, non-empty, says what the field means and must match across any types
    that share the field. Construction does not validate; these rules are checked when the registry
    is validated at load.

    `label`, non-empty, is the fixed wording the stored text is emitted behind so a reader can tell
    the texts surfaced together apart; like `description` it must match across any types that share
    the field, or the same text would be read behind different wording per page type.
    """
    field: str
    guidance_for: tuple[str, ...]
    description: str
    label: str
