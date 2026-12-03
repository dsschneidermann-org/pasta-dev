"""The pure write path: create a page, apply a command, compute legality.

Every function here is pure - it takes a `Page` (plus its `PageType` and an
`id_factory`) and returns a *new* `Page`, or raises a `PastaError`. It never
performs I/O and never mutates its input in place (it copies, edits, returns) -
the in-memory "copy-edit" half of the storage pattern in `store.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypeIs, assert_never

from . import fsm
from .errors import ConflictError, IllegalCommandError, NotFoundError, ValidationError
from .ids import IdFactory
from .model import JSONValue, Page
from .pagetypes.core.specs import BLOCK_ARRAY
from .pagetypes.core.args import ArgSpec, BlockKindSpec
from .pagetypes.core.commands import (
    AddBlockCommand,
    AddElementCommand,
    AddLinkCommand,
    AuthoringCommand,
    BaseCommand,
    BlockCommand,
    CommandSpec,
    CompoundCommand,
    ElementTransitionCommand,
    ElementWriteCommand,
    FieldCommand,
    RemoveBlockCommand,
    RemoveElementCommand,
    ReorderBlockCommand,
    ReorderElementCommand,
    SetElementFieldCommand,
    SetProseCommand,
    SetScalarCommand,
    SetTitleCommand,
    StatusTransitionCommand,
    TransitionCommand,
    is_field_setter,
)
from .pagetypes.core.fields import FieldSpec
from .pagetypes.core.validation import validate_arg_value
from .pagetypes.core.pagetype import PageType, initial_sections, get_pagetype_command, get_pagetype_field
from .pagetypes._registry import guard_production_type


@dataclass(frozen=True)
class BatchContext:
    """Shared across a mutatePageBatch: the ids created by earlier commands in the batch. Positioned
    placement skips these when matching precedingId, since a not-yet-committed id cannot be named by
    the caller. A single (non-batch) mutation passes no context."""
    created_ids: frozenset[str]


@dataclass
class CommandResult:
    page: Page
    created_id: str | None = None   # the new element id for add_* commands, else None
    # An add of a run of blocks creates several ids while reporting only the first, and the
    # batch's anchored-slot guard has to know the rest.
    created_ids: list[str] = field(default_factory=list)


def create_page(page_type: PageType, title: str, parent_id: str | None, id_factory: IdFactory) -> Page:
    """A fresh page of `page_type`, in its FSM's initial status, with empty sections."""
    # In test mode, refuse to instantiate a production page type even when handed a resolved
    # PageType directly (i.e. bypassing `get_page_type`) - the creation half of the off-limits guard.
    guard_production_type(page_type.tag)
    if not title or not title.strip():
        raise ValidationError("Page title must be a non-empty string.")
    return Page(
        id=id_factory(page_type.tag),
        type=page_type.tag,
        title=title,
        status=page_type.fsm.initial,
        parent_id=parent_id,
        child_ids=[],
        sections=initial_sections(page_type),
    )


def _is_populated(value: JSONValue) -> bool:
    """Whether a field value counts as "set" for a required-content precondition.

    Prose must be non-blank, a list must be non-empty, a scalar must be non-null.
    """
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    return True


def unmet_requirements(page: Page, command: CommandSpec) -> list[tuple[str, str]]:
    """The (section, field) preconditions of `command` that `page` does not yet satisfy."""
    unmet: list[tuple[str, str]] = []
    if not _is_status_transition(command):
        return unmet
    for section_key, field_key in command.requires:
        value = page.sections.get(section_key, {}).get(field_key)
        if not _is_populated(value):
            unmet.append((section_key, field_key))
    return unmet


def requires_reason(unmet: list[tuple[str, str]],
                    setters: dict[tuple[str, str], CommandSpec]) -> str:
    """'requires: ' and each unmet section.field, followed by ' (<setter>)' when it has one."""
    return "requires: " + ", ".join(
        f"{section}.{field} ({setters[(section, field)].name})" if (section, field) in setters
        else f"{section}.{field}"
        for section, field in unmet)


def _is_status_transition(command: CommandSpec) -> TypeIs[TransitionCommand | CompoundCommand]:
    """Whether `command` fires a PAGE status transition (a transition or a compound).

    Everything else - set/add/remove/reorder, and an `element_transition` (which fires an element's
    own FSM, not the page's) - is an AUTHORING command from the page's point of view.
    """
    return isinstance(command, StatusTransitionCommand)


def _topology_ok(command: CommandSpec, allowed_events: set[str]) -> bool:
    """Whether the FSM permits `command` from the current status (topology only)."""
    if _is_status_transition(command):
        return command.event in allowed_events
    return True


def _status_ok(page: Page, command: CommandSpec) -> bool:
    """Whether a content command is allowed in the page's current status (the plan `ready` lock)."""
    return command.legal_in is None or page.status in command.legal_in


def _opts_into_terminal_status(page: Page, command: CommandSpec) -> bool:
    """Whether `command` names the page's (terminal) status in an explicit `legal_in`, overriding the
    terminal-status authoring lock - how bookkeeping that outlives the work stays writable.

    Always explicit: `legal_in=None` (the default) says nothing about the terminal status and stays
    locked, as does a `legal_in` that omits it.
    """
    return command.legal_in is not None and page.status in command.legal_in


def legal_commands(page: Page, page_type: PageType, ignore_requirements: bool = False) -> dict[str, bool]:
    """Map each command name to whether it is legal for `page` right now.

    A command is legal when: the FSM permits it from the current status (content commands
    always pass this) AND, for a content command, its status is allowed by `legal_in`
    (the plan "ready" lock) AND every required-content precondition it declares is satisfied
    AND, in a terminal status (`fsm.terminal_states`), the command is either a status transition or
    one that names that status in its `legal_in` (see `_opts_into_terminal_status`) - authoring is
    locked once the work is finished, while any remaining transitions (e.g. `reopen`) stay legal.
    Cross-page checks (ref integrity, the `ship` guard) are enforced in the store, not here.

    `ignore_requirements=True` skips *only* the required-content preconditions, so a transition
    gated on unfilled required content still reports legal on the FSM topology alone. Used by doc
    generation to enumerate a status's outgoing transitions on a content-less page; FSM topology, the
    `legal_in` status-lock, and the terminal-status authoring lock are unaffected. Not exposed through
    the live describeMutations tool.
    """
    return {command.name: _is_legal(page, page_type, command, ignore_requirements)
            for command in page_type.commands}


def _is_legal(page: Page, page_type: PageType, command: CommandSpec,
              ignore_requirements: bool = False) -> bool:
    """Whether `command` is legal for `page` right now - the rule `legal_commands` documents."""
    allowed = fsm.allowed_events(page_type.fsm, page.status)
    in_terminal = page.status in page_type.fsm.terminal_states
    return (
        _topology_ok(command, allowed)
        and _status_ok(page, command)
        and (ignore_requirements or not unmet_requirements(page, command))
        # Terminal status: lock authoring, leave transitions (e.g. reopen) legal, and let a
        # command naming this status in `legal_in` opt back in.
        and (not in_terminal or _is_status_transition(command)
             or _opts_into_terminal_status(page, command))
    )


def command_arg_names(command: CommandSpec) -> tuple[list[str], list[str]]:
    """The (required, optional) argument names of `command` in declaration order, without the
    statusRevisionToken every command takes."""
    return ([arg.name for arg in command.args if arg.required],
            [arg.name for arg in command.args if not arg.required])


def first_allowed_status(page_type: PageType, command: CommandSpec) -> str | None:
    """The earliest status in FSM order that `command.legal_in` names, or the FSM's initial status
    when legal_in is unset; None when legal_in names no declared status."""
    if command.legal_in is None:
        return page_type.fsm.initial
    return next((status for status in page_type.fsm.states if status in command.legal_in), None)


def _field_setter_edge(page: Page, page_type: PageType, section: str, field: str,
                       command: CommandSpec, with_instruction: bool = True) -> dict[str, Any]:
    """One self-instructing `do` or `optional` field edge: edge='field' with the (section, field),
    the field's instruction (its FieldSpec.description), the single `command` that writes it, and
    that command's `requiredArgs` and `optionalArgs` - the argument names to call that command
    with. An argument's shape - its type, allowed values or array items - is not on the edge.
    `with_instruction=False` leaves the instruction out, for a field that is already written; the
    argument lists stay, since every write needs them."""
    edge: dict[str, Any] = {
        "pageId": page.id, "pageType": page.type, "edge": "field",
        "section": section, "field": field,
    }
    if with_instruction:
        field_spec = get_pagetype_field(page_type, section, field)
        edge["instruction"] = field_spec.description.strip() if field_spec is not None else ""
    edge["command"] = command.name
    edge["requiredArgs"], edge["optionalArgs"] = command_arg_names(command)
    edge["statusRevisionToken"] = page.status_revision_token
    return edge


def legal_field_setters(page_type: PageType,
                        legal: dict[str, bool]) -> dict[tuple[str, str], CommandSpec]:
    """(section, field) -> the field setter legal for it now, given `legal` from legal_commands.
    A page type declares at most one do-eligible setter per field (checked at registry load),
    so each key has one command."""
    setters: dict[tuple[str, str], CommandSpec] = {}
    for command in page_type.commands:
        if isinstance(command, FieldCommand) and is_field_setter(command) and legal.get(command.name):
            _ = setters.setdefault((command.section, command.field), command)
    return setters


def field_setter_edges(page: Page, page_type: PageType, *,
                       omit_populated_instructions: bool = False) -> list[dict[str, Any]]:
    """The stage-relevant field-setter `do` edges for `page` in its current status (pure).

    A field's setter belongs in `do` only when authoring that field is what advances the current
    stage: its (section, field) is a required precondition (`requires`) of a transition TOPOLOGICALLY
    legal from the current status, AND the setter is legal right now. Derived generically from the
    FSM - no per-page-type knowledge - so a status-scoped setter surfaces only where its field is a
    stage requirement, and the `legal_in=None` 'always legal' setters no longer add noise in statuses
    where their field is not the goal (e.g. setSummary while building).

    Every entry has one shape: `edge='field'` with the (section, field), the instruction, the
    single `command` that authors it, and that command's `requiredArgs` and `optionalArgs` (see
    `_field_setter_edge`). A field is one edge naming one command, because a field's whole
    authoring content is reachable in a single command - a blocks field takes its blocks as an
    array, and a list field's add carries the blocks its element is created holding. remove,
    reorder and the element-scoped block adds are never surfaced here; describeMutations reports
    them.

    `omit_populated_instructions` drops the instruction from the edge of a field that already holds
    content, so a caller that has just written it is not handed the same guidance again.
    """
    allowed = fsm.allowed_events(page_type.fsm, page.status)
    required = {
        section_field
        for command in page_type.commands
        if _is_status_transition(command) and command.event in allowed
        for section_field in command.requires
    }
    if not required:
        return []
    legal = legal_commands(page, page_type)
    setters = {target: command for target, command in legal_field_setters(page_type, legal).items()
               if target in required}
    return [_field_setter_edge(
                page, page_type, section, field, command,
                with_instruction=not (omit_populated_instructions and _is_populated(
                    page.sections.get(section, {}).get(field))))
            for (section, field), command in setters.items()]


def optional_field_setter_edges(page: Page, page_type: PageType, *,
                                omit_populated_instructions: bool = False) -> list[dict[str, Any]]:
    """The `optional` edges for `page` in its current status (pure).

    One per field setter legal now whose (section, field) no status transition of the page type
    requires, offered only in the setter's first allowed status - so a field the work may or may not
    need is named in the stage it belongs to, never in `do`. Same shape as a `do` field edge;
    `omit_populated_instructions` drops the instruction of a field that already holds content.
    """
    required = {section_field
                for command in page_type.commands if _is_status_transition(command)
                for section_field in command.requires}
    setters = legal_field_setters(page_type, legal_commands(page, page_type))
    return [_field_setter_edge(
                page, page_type, section, field, command,
                with_instruction=not (omit_populated_instructions and _is_populated(
                    page.sections.get(section, {}).get(field))))
            for (section, field), command in setters.items()
            if (section, field) not in required
            and first_allowed_status(page_type, command) == page.status]


def _can_act(page: Page, page_type: PageType, command: FieldCommand) -> bool:
    """Whether a command on existing content has something to act on in `page`: for an element
    transition, an element in a state its event moves from; for a reorder, two elements or blocks;
    for a remove, an edit, a flag or an element-scoped block add, one; for an element-scoped block
    remove or reorder, an element holding one (or two) blocks."""
    items: list[dict[str, Any]] = page.sections.get(command.section, {}).get(command.field) or []
    needed = 2 if isinstance(command, (ReorderElementCommand, ReorderBlockCommand)) else 1
    if isinstance(command, BlockCommand) and command.element_field is not None:
        if isinstance(command, AddBlockCommand):
            return len(items) >= 1
        return any(len(item.get(command.element_field) or []) >= needed for item in items)
    if isinstance(command, ElementTransitionCommand):
        field_spec = get_pagetype_field(page_type, command.section, command.field)
        lifecycle = field_spec.element_fsm if field_spec is not None else None
        sources = {source for event, source, _dest, _agency in (lifecycle.transitions if lifecycle else ())
                   if event == command.event}
        return any(item.get("status") in sources for item in items)
    return len(items) >= needed


def _element_edge(page: Page, section: str, field: str, command: CommandSpec) -> dict[str, Any]:
    """One `available` element edge: a command on existing elements of the (section, field), with
    the command's own short description and its argument names."""
    required, optional = command_arg_names(command)
    return {"pageId": page.id, "pageType": page.type, "edge": "element",
            "section": section, "field": field, "command": command.name,
            "description": command.description, "requiredArgs": required,
            "optionalArgs": optional, "statusRevisionToken": page.status_revision_token}


def available_edges(page: Page, page_type: PageType, *,
                    omit_populated_instructions: bool = False) -> list[dict[str, Any]]:
    """The `available` edges for `page` in its current status (pure): the commands that became
    available here, one edge per command, in declaration order.

    A setter for a field no status transition of the page type requires gives a field edge in its
    first allowed status. An element transition gives an element edge whenever an element is in a
    state it moves from. Every other command on existing elements - remove, reorder, edit, flag,
    element-scoped block command - gives an element edge only for a field offered now, in `do` or
    by a field edge here, that has something to act on.
    """
    required = {section_field
                for command in page_type.commands if _is_status_transition(command)
                for section_field in command.requires}
    legal = legal_commands(page, page_type)
    setters = {target: command for target, command in legal_field_setters(page_type, legal).items()
               if target not in required and first_allowed_status(page_type, command) == page.status}
    offered = {(edge["section"], edge["field"]) for edge in field_setter_edges(page, page_type)}
    offered |= setters.keys()
    edges: list[dict[str, Any]] = []
    for command in page_type.commands:
        if not isinstance(command, FieldCommand) or not legal.get(command.name):
            continue
        target = (command.section, command.field)
        if is_field_setter(command):
            if setters.get(target) is command:
                edges.append(_field_setter_edge(
                    page, page_type, command.section, command.field, command,
                    with_instruction=not (omit_populated_instructions and _is_populated(
                        page.sections.get(command.section, {}).get(command.field)))))
        elif ((isinstance(command, ElementTransitionCommand) or target in offered)
              and _can_act(page, page_type, command)):
            edges.append(_element_edge(page, command.section, command.field, command))
    return edges


def batch_args(entry: dict[str, Any]) -> dict[str, Any]:
    """A copy of one batch command's args, which must be an object when given."""
    args: JSONValue = entry.get("args")
    if args is None:
        return {}
    if not isinstance(args, dict):
        raise ValidationError(f"A command's args must be an object, got {type(args).__name__}.")
    return dict(args)


def apply_command(
    page: Page,
    page_type: PageType,
    command_name: str,
    args: dict[str, Any] | None,
    id_factory: IdFactory,
    batch_context: BatchContext | None = None,
) -> CommandResult:
    """Validate and apply one command, returning the resulting page (a fresh copy)."""
    args = args or {}
    command = get_pagetype_command(page_type, command_name)
    if command is None:
        raise ValidationError(
            f"Unknown command '{command_name}' for page type '{page_type.tag}'. " +
            f"Known commands: {', '.join(c.name for c in page_type.commands)}."
        )

    working = page.copy()
    # Backfill any section/field the page type declares now but this page predates - e.g. a
    # section added to the page type after this page was created - so the command below can
    # write into it instead of finding it missing.
    working.sections = initial_sections(page_type, working.sections)
    created_id, created_ids = _apply(working, page_type, command, args, id_factory, batch_context)
    return CommandResult(page=working, created_id=created_id, created_ids=created_ids)


# --- validation --------------------------------------------------------------
def _validate_args(command: CommandSpec, args: dict[str, Any]) -> None:
    known = {arg.name for arg in command.args}
    for key in args:
        if key not in known:
            raise ValidationError(f"Unknown argument '{key}' for command '{command.name}'.")
    for arg in command.args:
        present = arg.name in args and args[arg.name] is not None
        if arg.required and not present:
            raise ValidationError(f"Command '{command.name}' requires argument '{arg.name}'.")
        if not present:
            continue
        validate_arg_value(arg, args[arg.name])


def _check_legal(page: Page, page_type: PageType, command: CommandSpec) -> None:
    if _is_legal(page, page_type, command):
        return
    legal_now = sorted(name for name, ok in legal_commands(page, page_type).items() if ok)
    # Distinguish an unmet content precondition (the FSM allows the event, but required
    # fields are still empty) from a wrong-status transition, so the message names what to fix.
    allowed = fsm.allowed_events(page_type.fsm, page.status)
    unmet = unmet_requirements(page, command)
    if _topology_ok(command, allowed) and unmet:
        missing = ", ".join(f"{section}.{field}" for section, field in unmet)
        raise IllegalCommandError(
            f"Command '{command.name}' is blocked until these fields are set: {missing}.",
            legal=legal_now,
        )
    raise IllegalCommandError(
        f"Command '{command.name}' is not legal for a '{page.type}' page in status " +
        f"'{page.status}'. Legal commands now: {', '.join(legal_now) or '(none)'}.",
        legal=legal_now,
    )


# --- application (dispatch by command kind) ----------------------------------
def step_args(step: AuthoringCommand, args: dict[str, Any]) -> dict[str, Any]:
    """The subset of a compound's args that one of its steps declares."""
    declared = {arg.name for arg in step.args}
    return {name: value for name, value in args.items() if name in declared}


def _apply(
    page: Page,
    page_type: PageType,
    command: CommandSpec,
    args: dict[str, Any],
    id_factory: IdFactory,
    batch_context: BatchContext | None = None,
) -> tuple[str | None, list[str]]:
    """Validate one command's args and legality, then apply it, returning (the id reported
    positionally, every id it created). A compound applies each of its steps through this same path.

    The two differ only for a block add, which creates a whole run while `createdIds` stays one
    id per command; every other command creates at most one and reports it as both.
    """
    _validate_args(command, args)
    _check_legal(page, page_type, command)
    match command:
        case SetScalarCommand() | SetProseCommand():
            page.sections[command.section][command.field] = args[command.args[0].name]
            return None, []
        case AddElementCommand():
            created, created_ids = _add_element(page, page_type, command, args, id_factory,
                                                batch_context)
            return created, created_ids
        case SetElementFieldCommand():
            _set_element_field(page, command, args)
            return None, []
        case ElementTransitionCommand():
            _element_transition(page, page_type, command, args)
            return None, []
        case ReorderElementCommand() | ReorderBlockCommand():
            _reorder_entry(page, command, args, batch_context)
            return None, []
        case RemoveElementCommand() | RemoveBlockCommand():
            _remove_by_id(page, command, args)
            return None, []
        case AddLinkCommand():
            # Append a typed outgoing edge to Page.links. The cross-page rules (target exists, source
            # non-archived, no self-link, no duplicate edge) are enforced in the store's _check_link
            # precheck before this runs - the pure core, like inline-ref handling, trusts that check.
            page.links.append({"to": args["toId"], "role": args["role"].strip()})
            return None, []
        case SetTitleCommand():
            # Rename the page in place - the page-command alias for the top-level renamePage tool. Reject a
            # blank title with the SAME message as store.rename_page / create_page (a title is a display
            # label, never an identifier, so no uniqueness or cross-page check applies).
            title = args["title"]
            if not isinstance(title, str) or not title.strip():
                raise ValidationError("Page title must be a non-empty string.")
            page.title = title
            return None, []
        case AddBlockCommand():
            return _add_block(page, command, args, id_factory, batch_context)
        case TransitionCommand():
            page.status = fsm.fire(page_type.fsm, page.status, command.event)
            return None, []
        case CompoundCommand():
            created_id: str | None = None
            created_ids: list[str] = []
            for step in command.steps:
                step_created, step_ids = _apply(page, page_type, step, step_args(step, args),
                                                id_factory, batch_context)
                if step_created is not None:
                    created_id = step_created
                created_ids.extend(step_ids)
            page.status = fsm.fire(page_type.fsm, page.status, command.event)
            return created_id, created_ids
        case _:
            assert_never(command)


def _create_blocks(entries: list[dict[str, Any]], block_kinds: tuple[BlockKindSpec, ...],
                 id_factory: IdFactory) -> list[dict[str, Any]]:
    """Id'd blocks from validated argument entries - the one place a block is built.

    Every path goes through here - a page-level add, an element-scoped add, and an element
    created holding its blocks - so a block is indistinguishable key for key whichever command
    made it. The kind is known to be one the field declares: validate_block ran before this.
    """
    made: list[dict[str, Any]] = []
    for entry in entries:
        block_kind = next(block for block in block_kinds if block.kind == entry["kind"])
        block: dict[str, Any] = {"id": id_factory(""), "kind": block_kind.kind}
        for body in block_kind.body_args:
            block[body.name] = entry.get(body.name)
        made.append(block)
    return made


def _element_blocks_from_args(field_spec: FieldSpec, args: dict[str, Any],
                              id_factory: IdFactory) -> dict[str, list[dict[str, Any]]]:
    """The id'd block arrays for an element being created: one per declared block field, read from
    the same-named optional argument. A field with no argument starts empty."""
    return {
        element_blocks.field: _create_blocks(
            args.get(element_blocks.field) or [], element_blocks.block_kinds, id_factory)
        for element_blocks in field_spec.element_blocks
    }


def _add_element(page: Page, page_type: PageType, command: AddElementCommand,
                 args: dict[str, Any], id_factory: IdFactory,
                 batch_context: BatchContext | None = None) -> tuple[str, list[str]]:
    """Create a list element, returning its id and every id the command created.

    An element created holding blocks creates those blocks' ids too. They are reported so the
    batch's anchored-slot guard can skip ids the caller had no way to name.
    """
    element: dict[str, Any] = {"id": id_factory("")}
    for element_field, arg_name in command.element_map:
        element[element_field] = args.get(arg_name)   # optional args default to None
    # If the list has an element-FSM, the new element starts at that FSM's initial status.
    field_spec = get_pagetype_field(page_type, command.section, command.field)
    created: list[str] = [element["id"]]
    if field_spec is not None:
        if field_spec.element_fsm is not None:
            element["status"] = field_spec.element_fsm.initial
        # A declared block field is created from its own argument, or empty when none was given.
        blocks = _element_blocks_from_args(field_spec, args, id_factory)
        element.update(blocks)
        created.extend(block["id"] for made in blocks.values() for block in made)
    _place_entry(page.sections[command.section][command.field], element, command, args, batch_context)
    return element["id"], created


def _apply_element_writes(element: dict[str, Any], command: ElementWriteCommand,
                          args: dict[str, Any]) -> None:
    """Set an element's mapped-arg fields and any literal `element_const` fields in place. A mapped
    arg sent as null counts as not sent, so a write never blanks a field."""
    for element_field, arg_name in command.element_map:
        if args.get(arg_name) is not None:
            element[element_field] = args[arg_name]
    for element_field, value in command.element_const:
        element[element_field] = value


def _find_element_by_id(entries: list[dict[str, Any]], target_id: str, context: str) -> dict[str, Any]:
    """The list element with `target_id` in `entries`, under the wording elements have always
    used, so an author can tell which of the two ids - element or block - was wrong."""
    for element in entries:
        if element.get("id") == target_id:
            return element
    raise NotFoundError(f"No element with id '{target_id}' in {context}.")


def _element_field(command: FieldCommand) -> str | None:
    """The element field holding the blocks an element-scoped block command addresses, else None."""
    return command.element_field if isinstance(command, BlockCommand) else None


def _entry_context(command: FieldCommand, args: dict[str, Any]) -> str:
    """The list a command addresses, named for an error message: `steps.items`, or
    `steps.items[<elementId>].detail` when the command is element-scoped."""
    base = f"{command.section}.{command.field}"
    element_field = _element_field(command)
    if element_field is None:
        return base
    return f"{base}[{args[command.args[0].name]}].{element_field}"


def _target_entries(page: Page, command: FieldCommand, args: dict[str, Any]) -> list[dict[str, Any]]:
    """The entry list a list/blocks command operates on: the section's own field, or - when the
    command is element-scoped - the block array on the element named by args[0].

    The array is created when the element does not carry it yet, which is what lets an element
    stored before the field was declared accept its first block.
    """
    entries: list[dict[str, Any]] = page.sections[command.section][command.field]
    element_field = _element_field(command)
    if element_field is None:
        return entries
    element = _find_element_by_id(entries, args[command.args[0].name],
                                  f"{command.section}.{command.field}")
    blocks: list[dict[str, Any]] | None = element.get(element_field)
    if not isinstance(blocks, list):
        blocks = []
        element[element_field] = blocks
    return blocks


def _entry_id(command: FieldCommand, args: dict[str, Any]) -> str:
    """The id of the entry a command targets. args[0] is the id by convention; an element-scoped
    remove/reorder spends args[0] on the element that holds the field, so its entry id is args[1]."""
    return args[command.args[1 if _element_field(command) is not None else 0].name]


def _find_element(page: Page, command: ElementWriteCommand, args: dict[str, Any]) -> dict[str, Any]:
    return _find_element_by_id(page.sections[command.section][command.field],
                               args[command.args[0].name],   # args[0] is the id by convention
                               f"{command.section}.{command.field}")


def _set_element_field(page: Page, command: ElementWriteCommand, args: dict[str, Any]) -> None:
    """Set fields on an existing list element (args[0] identifies it by id), id preserved. An edit -
    mapped args and no constant - must write at least one field, or it would silently do nothing."""
    if (command.element_map and not command.element_const
            and all(args.get(arg_name) is None for _, arg_name in command.element_map)):
        raise ValidationError(
            f"Command '{command.name}' names no field to change: send at least one of " +
            ", ".join(arg_name for _, arg_name in command.element_map) + ".")
    _apply_element_writes(_find_element(page, command, args), command, args)


def _element_transition(page: Page, page_type: PageType, command: ElementTransitionCommand,
                        args: dict[str, Any]) -> None:
    """Fire the element's own FSM event (e.g. a step todo->done), then apply any field writes."""
    field_spec = get_pagetype_field(page_type, command.section, command.field)
    if field_spec is None or field_spec.element_fsm is None:
        raise ValidationError(f"{command.section}.{command.field} has no element FSM to drive.")
    element = _find_element(page, command, args)
    current = element.get("status", field_spec.element_fsm.initial)
    element["status"] = fsm.fire(field_spec.element_fsm, current, command.event)   # rejects illegal marks
    _apply_element_writes(element, command, args)


def resolve_anchored_slot(ids: list[str], index: int, preceding_id: str | None, context: str,
                          batch_context: BatchContext | None = None) -> int:
    """The validated insert/move slot for an anchored, stale-read-safe operation - the shared guard.

    `ids` is the ordered list the entry will occupy (for a move: with the moving entry already
    removed). The slot is `index`, and `preceding_id` must be the id currently immediately before it
    (None iff `index` is 0). One check makes the operation safe under a stale read - a drifted index
    or a predecessor that is no longer there is rejected instead of silently landing in the wrong
    place. Because the expected predecessor is derived from the current list, it also enforces that
    `preceding_id` is supplied for any non-front slot (a null can only match `index` 0) and omitted
    for the front. `context` names the list for the error message (e.g. `steps.items`, or the
    children of a page). Shared by block/element reorder + positioned insert (via `_resolve_slot`)
    and page reorder (store.reorder_page).
    """
    if not 0 <= index <= len(ids):
        raise ValidationError(f"index {index} is out of range [0, {len(ids)}] for {context}.")
    # Opaque-id placement: skip left over ids the batch created earlier (the caller cannot name a
    # not-yet-committed id), so precedingId anchors on the first COMMITTED id. No batch => strict.
    created_ids: frozenset[str] = batch_context.created_ids if batch_context is not None else frozenset()
    j = index - 1
    while j >= 0 and ids[j] in created_ids:
        j -= 1
    expected = None if j < 0 else ids[j]
    if preceding_id != expected:
        raise ConflictError(
            f"Stale read: expected the entry before position {index} in {context} to be " +
            f"{expected!r}, but precedingId={preceding_id!r}. Re-read and retry."
        )
    return index


def _resolve_slot(entries: list[dict[str, Any]], index: int, preceding_id: str | None,
                  context: str, batch_context: BatchContext | None = None) -> int:
    """The anchored slot for a positioned add or a block/element reorder (see resolve_anchored_slot).

    `entries` is the list[dict] the item will occupy - for a reorder, with the moving item already
    removed - and `context` names that list, so an element-scoped block reports the element it
    happened in. Delegates to the shared id-list guard on the entries' ids.
    """
    return resolve_anchored_slot([entry["id"] for entry in entries], index, preceding_id,
                                 context, batch_context)


def _reject_dangling_preceding(command: BaseCommand, args: dict[str, Any]) -> None:
    """`precedingId` anchors a positioned insert, so it is meaningless without an `index`."""
    if args.get("index") is None and args.get("precedingId") is not None:
        raise ValidationError(
            f"Command '{command.name}': precedingId requires an index - it anchors a positioned insert."
        )


def _place_entry(entries: list[dict[str, Any]], entry: dict[str, Any],
                 command: FieldCommand, args: dict[str, Any],
                 batch_context: BatchContext | None = None, offset: int = 0) -> None:
    """Append `entry`, or insert it at a guarded position when the command was given an `index`.

    `index` / `precedingId` are positional args (never in `element_map`), so they never leak into
    the entry body. Omit `index` -> append (and `precedingId` must be omitted too); give `index` ->
    the shared anchor guard runs against the current list before inserting.

    `offset` places a run of entries contiguously from one anchored slot: the guard resolves once,
    against the slot the run starts at, and each later member lands immediately after the one
    before it. Without it, N positioned inserts would each resolve the same index and the run
    would come out reversed.
    """
    index = args.get("index")
    preceding_id = args.get("precedingId")
    if index is None:
        _reject_dangling_preceding(command, args)
        entries.append(entry)
        return
    if offset == 0:
        slot = _resolve_slot(entries, index, preceding_id, _entry_context(command, args),
                             batch_context)
    else:
        # _resolve_slot returns `index` itself once the anchor checks out, so the run continues
        # from there rather than re-resolving an anchor that its own earlier members have moved.
        slot = index + offset
    entries.insert(slot, entry)


def _reorder_entry(page: Page, command: FieldCommand, args: dict[str, Any],
                   batch_context: BatchContext | None = None) -> None:
    """Move one element/block to an anchored position within its list/blocks field.

    Backs both reorder_element and reorder_block (one implementation, two kinds - as remove_element /
    remove_block already are). Names only the moved id (args[0]), its destination `toIndex`, and the
    `precedingId` that must sit just before it - so a concurrent edit elsewhere can neither drop an id
    (the old whole-list reorder's failure) nor let the item land in a stale slot (the old index-only
    move's failure). `toIndex` is the resting index in the list *after* the item is removed.
    """
    target_id = _entry_id(command, args)
    to_index = args["toIndex"]
    preceding_id = args.get("precedingId")
    context = _entry_context(command, args)
    entries = _target_entries(page, command, args)
    for index, entry in enumerate(entries):
        if entry.get("id") == target_id:
            moving = entries.pop(index)
            slot = _resolve_slot(entries, to_index, preceding_id, context, batch_context)
            entries.insert(slot, moving)
            return
    raise NotFoundError(f"No entry with id '{target_id}' in {context}.")


def _block_array_arg(command: CommandSpec) -> ArgSpec | None:
    """The array argument a block add carries its run in."""
    return next((arg for arg in command.args if arg.content == BLOCK_ARRAY), None)


def _add_block(page: Page, command: AddBlockCommand, args: dict[str, Any], id_factory: IdFactory,
               batch_context: BatchContext | None = None) -> tuple[str | None, list[str]]:
    """Add a run of blocks to a blocks field - the section's own, or an element's when the command
    carries element_field. Appends, or inserts the whole run contiguously at a guarded `index`.

    Returns the first id created (None for an empty run) and every id created. An empty
    `blocks` array is legal and writes nothing.
    """
    array_arg = _block_array_arg(command)
    if array_arg is None:                            # unreachable: every add declares one
        raise ValidationError(f"Command '{command.name}' declares no blocks argument.")
    _reject_dangling_preceding(command, args)
    blocks = _create_blocks(args.get(array_arg.name) or [], array_arg.block_kinds or (), id_factory)
    entries = _target_entries(page, command, args)
    for offset, block in enumerate(blocks):
        _place_entry(entries, block, command, args, batch_context, offset=offset)
    created = [block["id"] for block in blocks]
    return (created[0] if created else None), created


def _remove_by_id(page: Page, command: FieldCommand, args: dict[str, Any]) -> None:
    """Remove an id'd entry (list element or block) from a list/blocks field."""
    target_id = _entry_id(command, args)
    context = _entry_context(command, args)
    entries = _target_entries(page, command, args)
    for index, entry in enumerate(entries):
        if entry.get("id") == target_id:
            del entries[index]
            return
    raise NotFoundError(f"No entry with id '{target_id}' in {context}.")
