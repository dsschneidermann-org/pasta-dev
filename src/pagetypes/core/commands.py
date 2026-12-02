"""How a page type declares its commands, and the page type itself."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import ClassVar

from .args import (
    _INDEX,
    _PRECEDING,
    ArgSpec,
    _array,
    _integer,
    _same_named,
    _text,
)
from .specs import (
    ADD_BLOCK,
    ADD_ELEMENT,
    ADD_LINK,
    BLOCK_ARRAY,
    COMPOUND,
    ELEMENT_TRANSITION,
    REMOVE_BLOCK,
    REMOVE_ELEMENT,
    REORDER_BLOCK,
    REORDER_ELEMENT,
    SET_ELEMENT_FIELD,
    SET_PROSE,
    SET_SCALAR,
    SET_TITLE,
    TRANSITION,
    ChildStateGuard,
    LinkGuard,
    ParentHold,
    ParentStateGuard,
    RefCheck,
)


@dataclass(frozen=True, kw_only=True)
class BaseCommand:
    """What every command carries. A command's fields are exactly the ones its kind uses, so each
    kind is its own class and `kind` is a class constant rather than a constructor argument."""
    kind: ClassVar[str]
    name: str
    description: str = ""
    args: tuple[ArgSpec, ...] = ()
    # Where this command is legal (None = any status). The uniform "where-legal" declaration:
    #   - content command: the statuses it may run in (a status-scoped lock);
    #   - status transition: the SOURCE status(es) of the edge (paired with `dest`), from which the
    #     page FSM table is derived. Not surfaced in the command summary for transitions (the source
    #     is already reported via the derived FSM transition list), so describe output is unchanged.
    legal_in: tuple[str, ...] | None = None
    agency: str = "agent"                       # "agent" | "human" | "either" (informational this pass)


@dataclass(frozen=True, kw_only=True)
class FieldCommand(BaseCommand):
    """A command that writes into one (section, field) of the page."""
    section: str
    field: str


@dataclass(frozen=True, kw_only=True)
class SetScalarCommand(FieldCommand):
    kind: ClassVar[str] = SET_SCALAR


@dataclass(frozen=True, kw_only=True)
class SetProseCommand(FieldCommand):
    kind: ClassVar[str] = SET_PROSE


@dataclass(frozen=True, kw_only=True)
class AddElementCommand(FieldCommand):
    kind: ClassVar[str] = ADD_ELEMENT
    # (elementField, argName) pairs mapping args onto the new element.
    element_map: tuple[tuple[str, str], ...] = ()
    # cross-page integrity check on an arg naming an element elsewhere (evaluated in the store)
    ref_check: RefCheck | None = None


@dataclass(frozen=True, kw_only=True)
class RemoveElementCommand(FieldCommand):
    kind: ClassVar[str] = REMOVE_ELEMENT


@dataclass(frozen=True, kw_only=True)
class ReorderElementCommand(FieldCommand):
    kind: ClassVar[str] = REORDER_ELEMENT


@dataclass(frozen=True, kw_only=True)
class ElementWriteCommand(FieldCommand):
    """A command on an existing list element, identified by args[0]."""
    # (elementField, argName) pairs mapping args onto the element.
    element_map: tuple[tuple[str, str], ...] = ()
    # literal (elementField, flag) pairs to stamp onto the element (the flag-setting shape).
    element_const: tuple[tuple[str, bool], ...] = ()


@dataclass(frozen=True, kw_only=True)
class SetElementFieldCommand(ElementWriteCommand):
    kind: ClassVar[str] = SET_ELEMENT_FIELD


@dataclass(frozen=True, kw_only=True)
class ElementTransitionCommand(ElementWriteCommand):
    kind: ClassVar[str] = ELEMENT_TRANSITION
    event: str                                  # the element-FSM event fired on the element


@dataclass(frozen=True, kw_only=True)
class BlockCommand(FieldCommand):
    """A command on a blocks array - the section's own, or one held by a list element."""
    # The LIST element field holding the blocks; None = the section's own blocks field. When set,
    # args[0] is the element id and - for remove/reorder - args[1] is the block id.
    element_field: str | None = None


@dataclass(frozen=True, kw_only=True)
class AddBlockCommand(BlockCommand):
    kind: ClassVar[str] = ADD_BLOCK


@dataclass(frozen=True, kw_only=True)
class RemoveBlockCommand(BlockCommand):
    kind: ClassVar[str] = REMOVE_BLOCK


@dataclass(frozen=True, kw_only=True)
class ReorderBlockCommand(BlockCommand):
    kind: ClassVar[str] = REORDER_BLOCK


@dataclass(frozen=True, kw_only=True)
class StatusTransitionCommand(BaseCommand):
    """A command that moves the page's own status along one FSM edge."""
    event: str
    # The destination status. Paired with `legal_in` (the source status(es)), this is the single
    # home for a status edge - `_status_transitions(page_type)` derives the whole page FSM table
    # from these.
    dest: str
    # (section, field) pairs that must be populated before the transition is legal - a
    # required-content precondition on top of the FSM topology.
    requires: tuple[tuple[str, str], ...] = ()
    # cross-page transition guards (evaluated in the store)
    guards: tuple[ChildStateGuard, ...] = ()
    # cross-page guard over the PARENT's status (evaluated in the store) - see ParentStateGuard
    parent_guards: tuple[ParentStateGuard, ...] = ()
    # keeps the page waiting in this transition's source status until its parent reaches a stage
    # (evaluated in the store) - see ParentHold
    holds: tuple[ParentHold, ...] = ()
    # cross-page guard over the pages this page links to (evaluated in the store) - see LinkGuard
    link_guards: tuple[LinkGuard, ...] = ()


@dataclass(frozen=True, kw_only=True)
class TransitionCommand(StatusTransitionCommand):
    kind: ClassVar[str] = TRANSITION


@dataclass(frozen=True, kw_only=True)
class CompoundCommand(StatusTransitionCommand):
    """Applies its steps in order, each as a command in its own right, then fires its own transition."""
    kind: ClassVar[str] = COMPOUND
    steps: tuple[AuthoringCommand, ...]

    def __post_init__(self) -> None:
        for step in self.steps:
            if isinstance(step, StatusTransitionCommand):
                raise ValueError(f"CompoundCommand({self.name!r}): step {step.name!r} is a status " +
                                 "transition - a compound fires only its own event")


@dataclass(frozen=True, kw_only=True)
class AddLinkCommand(BaseCommand):
    kind: ClassVar[str] = ADD_LINK


@dataclass(frozen=True, kw_only=True)
class SetTitleCommand(BaseCommand):
    kind: ClassVar[str] = SET_TITLE


type AuthoringCommand = (SetScalarCommand | SetProseCommand | AddElementCommand | RemoveElementCommand
                         | ReorderElementCommand | SetElementFieldCommand | ElementTransitionCommand
                         | AddBlockCommand | RemoveBlockCommand | ReorderBlockCommand
                         | AddLinkCommand | SetTitleCommand)
type CommandSpec = AuthoringCommand | TransitionCommand | CompoundCommand


# --- Field-op command helpers (the CommandSpec analog of _scalar/_prose/_list/_blocks) --------
# Each is a PURE factory returning a CommandSpec (or a tuple of them) to spread into a PageType's
# `commands=(...)`, in the same family/style as the FieldSpec helpers above. The first positional
# argument is the section; every other argument is named. Command names and the remove/reorder
# `<noun>Id` arg are DERIVED from the section/field so the minimal call carries no name plumbing
# (list_cmds("constraints", ...) -> addConstraint/removeConstraint/reorderConstraint). A `name=`
# override preserves a name the derivation would not produce. A flow-populated list asks list_cmds for
# a subset (e.g. reorder only, add=False/remove=False); an add-only list drops remove/reorder the same
# way.


def _cap(word: str) -> str:
    """'summary' -> 'Summary' (leaving the rest of the word as-is, so 'dataModel' -> 'DataModel')."""
    return word[:1].upper() + word[1:]


def _a(word: str) -> str:
    """The indefinite article for `word`, so a generated description reads 'an invariant' / 'a step'."""
    return "an" if word[:1].lower() in "aeiou" else "a"


def _singular(word: str) -> str:
    """A small, rule-based singularizer for deriving a command noun from a (plural) field/section key
    ('codeReferences'->'codeReference', 'dependencies'->'dependency', 'documentation' unchanged). A
    plural the rule mishandles is fixed by passing `singular=` to the helper."""
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("s"):
        return word[:-1]
    return word


def _setter_label(section: str, field: str, label: str | None) -> str:
    """The noun a field setter's short description reads with: the explicit `label`, else the word its
    command name is derived from - the section for the conventional 'body' field, the field key
    otherwise. A camelCase key, or a section displayed under another name, passes `label=`."""
    return label or (section if field == "body" else field)


def set_prose_cmd(section: str, *, field: str = "body", name: str | None = None,
                  label: str | None = None,
                  legal_in: tuple[str, ...] | None = None) -> CommandSpec:
    """A SET_PROSE command for a prose field; name defaults to set<Section> (setSummary, setOverview)
    and the description to 'set the <section>'. The field's instruction is not copied here."""
    return SetProseCommand(name=name or f"set{_cap(section)}",
                           description=f"set the {_setter_label(section, field, label)}",
                           section=section, field=field, args=(_text(),), legal_in=legal_in)


def set_scalar_cmd(section: str, field: str, *, name: str | None = None,
                   label: str | None = None,
                   choices: tuple[str, ...] | None = None,
                   legal_in: tuple[str, ...] | None = None) -> CommandSpec:
    """A SET_SCALAR command; name defaults to set<Field> (setKind, setComponent) and the description
    to 'set the <field>'. The single arg is named after the field and carries the field's `choices`
    when it is an enum. The field's instruction is not copied here."""
    return SetScalarCommand(name=name or f"set{_cap(field)}",
                            description=f"set the {_setter_label(section, field, label)}",
                            section=section, field=field,
                            args=(_text(field, choices=choices),), legal_in=legal_in)


def list_cmds(section: str, *, field: str = "items", singular: str | None = None,
              label: str | None = None, add_args: tuple[ArgSpec, ...] | None = None,
              element_blocks: tuple[str, ...] = (),
              legal_in: tuple[str, ...] | None = None, ref_check: RefCheck | None = None,
              add: bool = True, remove: bool = True, reorder: bool = True,
              editable: bool = False,
              add_name: str | None = None, remove_name: str | None = None,
              reorder_name: str | None = None) -> tuple[CommandSpec, ...]:
    """The add/remove/reorder commands for a list field; select a subset with add=/remove=/reorder=
    (a flow-populated list that is filled elsewhere asks for its reorder only). The noun (command
    names + `<noun>Id` arg) is the singular of the field when it is not the generic 'items', else
    of the section; `singular=` overrides an irregular plural. The add's element_map is derived
    from `add_args` (each mapped onto a same-named element field, so `add_args` names are the
    field names), and _INDEX/_PRECEDING are appended to it; the reorder carries the anchored
    (toIndex + precedingId) stale-read guard - so the 'every list field has a reorder' and 'every
    add supports positioned insert' invariants hold by construction. An add that references
    another page carries a `ref_check`; the remove and reorder name an element already on this
    page, so they do not.

    `editable` adds edit<Noun>(<noun>Id, ...), a SET_ELEMENT_FIELD over the add's args made
    optional, so an element is corrected in place: only the fields sent are written, and it keeps
    its id, position and status. A ref-checked list cannot be editable, because references are
    checked on adds only.

    `element_blocks` names the element fields whose blocks the add can carry. Each gives the
    add one optional array arg named after that element field, holding the blocks the element is
    created with - so creating an element and giving it content is one command, and a batch never
    has to name an id it has not committed. Those args stay out of element_map, because the raw
    argument is never written onto the element; the add converts it into id'd blocks. Only the
    names are given here, because they decide the add's argument list; the kinds each one accepts
    are resolved by PageType from the field's own declaration, and a name the field does not
    declare as block-bearing is rejected there."""
    noun = singular or _singular(field if field != "items" else section)
    cap, id_arg, label = _cap(noun), f"{noun}Id", label or noun
    block_args = tuple(
        _array(name, content=BLOCK_ARRAY, required=False,
               description=f"the {name} blocks to create the {noun} with")
        for name in element_blocks)
    out: list[CommandSpec] = []
    if add:
        out.append(AddElementCommand(name=add_name or f"add{cap}", description=f"add {_a(label)} {label}",
                                     section=section, field=field,
                                     args=(*(add_args or tuple()), *block_args, _INDEX, _PRECEDING),
                                     element_map=_same_named(add_args or tuple()),
                                     ref_check=ref_check, legal_in=legal_in))
    if remove:
        out.append(RemoveElementCommand(name=remove_name or f"remove{cap}",
                                        description=f"remove {_a(label)} {label}",
                                        section=section, field=field, args=(_text(id_arg),),
                                        legal_in=legal_in))
    if reorder:
        out.append(ReorderElementCommand(
            name=reorder_name or f"reorder{cap}",
            description=f"move {_a(label)} {label} to an anchored position (precedingId guards a stale read)",
            section=section, field=field,
            args=(_text(id_arg), _integer("toIndex"), _PRECEDING), legal_in=legal_in))
    if editable:
        if ref_check is not None:
            raise ValueError(f"list_cmds({section!r}): an editable list cannot carry a ref_check - " +
                             "references are checked on adds only, so an edit would bypass it")
        edit_args = tuple(replace(arg, required=False) for arg in add_args or ())
        out.append(SetElementFieldCommand(
            name=f"edit{cap}", description=f"edit {_a(label)} {label} in place",
            section=section, field=field, args=(_text(id_arg), *edit_args),
            element_map=_same_named(edit_args), legal_in=legal_in))
    return tuple(out)


def element_cmds(section: str, *, field: str = "items", singular: str | None = None,
                 marks: tuple[tuple[str, str, str, tuple[ArgSpec, ...]] | tuple[str, str, str], ...],
                 legal_in: tuple[str, ...] | None = None) -> tuple[CommandSpec, ...]:
    """ELEMENT_TRANSITION commands for an element-FSM list. Each `marks` entry is
    (name, event, description) or (name, event, description, extra_args) - the derived `<noun>Id` arg
    identifies the element, and any `extra_args` are appended and mapped onto same-named element fields
    (so a transition can also write a field, not just fire its event)."""
    id_arg = f"{singular or _singular(section)}Id"
    out: list[CommandSpec] = []
    for mark in marks:
        name, event, description = mark[0], mark[1], mark[2]
        extra = mark[3] if len(mark) == 4 else ()
        out.append(ElementTransitionCommand(name=name, description=description, section=section,
                                            field=field, event=event, args=(_text(id_arg), *extra),
                                            element_map=_same_named(extra), legal_in=legal_in))
    return tuple(out)


def set_element_field_cmd(section: str, *, name: str, const: tuple[str, bool], description: str = "",
                          field: str = "items", singular: str | None = None,
                          legal_in: tuple[str, ...] | None = None) -> CommandSpec:
    """A SET_ELEMENT_FIELD command that stamps a constant `(field, value)` onto the id'd element - the
    flag-setting shape (raise a fixed flag on one element without touching the rest)."""
    id_arg = f"{singular or _singular(section)}Id"
    return SetElementFieldCommand(name=name, description=description, section=section, field=field,
                                  args=(_text(id_arg),), element_const=(const,), legal_in=legal_in)


def is_field_setter(command: CommandSpec) -> bool:
    """Whether `command` writes typed field content into a (section, field).

    A SET_SCALAR, a SET_PROSE, an ADD_ELEMENT (including the element-FSM adds addStep / addCase /
    askQuestion), or a page-level ADD_BLOCK. Not setters: an element-scoped ADD_BLOCK (the element
    it fills must exist first, so it is not a stage's own work), REMOVE_* / REORDER_* (structure,
    not content), SET_ELEMENT_FIELD (a write to an existing element - a flag or an in-place edit),
    ELEMENT_TRANSITION (fires an element's own FSM), TRANSITION / COMPOUND (page-status edges), and
    the universal ADD_LINK / SET_TITLE.

    The page-type-agnostic classifier behind the self-direction `do` list, where each field gets
    one entry naming the one command that authors it. It lives here rather than beside that
    rollup because PageType's post-init validation needs it too and this module cannot import
    commands.py, so the rollup and the declaration-time check read one rule.
    """
    if isinstance(command, AddBlockCommand):
        return command.element_field is None
    return isinstance(command, (SetScalarCommand, SetProseCommand, AddElementCommand))


def blocks_cmds(section: str, *, field: str = "body", label: str | None = None,
                add_name: str | None = None,
                remove_name: str = "removeBlock", remove_desc: str = "remove a block",
                reorder_name: str = "reorderBlock", reorder_desc: str | None = None,
                legal_in: tuple[str, ...] | None = None) -> tuple[CommandSpec, ...]:
    """A blocks field's whole authoring surface: add, remove, reorder - three commands.

    The field declares its vocabulary once and PageType resolves it onto the add's argument, so
    the command and the validator read one declaration. A block's kind travels as data inside the
    argument, which is what replaces one add per kind.

        add -> add<Label>(blocks, index?, precedingId?)      ADD_BLOCK

    There is no in-place edit: a block is replaced by removing it and adding at its slot, which
    the add's `index` / `precedingId` already express. The replacement is a new block with a new
    id, and that is the whole rule - a block is created as part of a run and afterwards only ever
    addressed, moved or dropped by id.

    `Label` follows _setter_label - the section for the conventional `body` field, the field key
    otherwise - so a call carries no name plumbing; `label=` / `add_name=` override where the
    derivation reads badly. remove and reorder keep the names, defaults and argument shapes they
    have always had. A type with more than one blocks field passes distinct remove_name /
    reorder_name so command names stay unique.
    """
    noun = _setter_label(section, field, label)
    cap = _cap(noun)
    reorder_desc = reorder_desc or (
        "move a block to an anchored position (precedingId guards a stale read)")
    add = AddBlockCommand(
        name=add_name or f"add{cap}", description=f"add blocks to the {noun}",
        section=section, field=field,
        args=(_array("blocks", content=BLOCK_ARRAY,
                     description="the blocks to add, each naming its own kind"),
              _INDEX, _PRECEDING),
        legal_in=legal_in)
    remove = RemoveBlockCommand(name=remove_name, description=remove_desc, section=section,
                                field=field, args=(_text("blockId"),), legal_in=legal_in)
    reorder = ReorderBlockCommand(name=reorder_name, description=reorder_desc, section=section,
                                  field=field,
                                  args=(_text("blockId"), _integer("toIndex"), _PRECEDING),
                                  legal_in=legal_in)
    return (add, remove, reorder)


def element_blocks_cmds(section: str, element_field: str, *, field: str = "items",
                        singular: str | None = None,
                        legal_in: tuple[str, ...] | None = None) -> tuple[CommandSpec, ...]:
    """The same three commands for one block-bearing element field, each led by the element id.

        add     -> add<Noun><Field>(<noun>Id, blocks, index?, precedingId?)
        remove  -> remove<Field>Block(<noun>Id, blockId)
        reorder -> reorder<Field>Block(<noun>Id, blockId, toIndex, precedingId?)

    The element noun leads and the declared field key follows, with no pluralizing, so a step's
    detail reads addStepDetail. remove and reorder keep the names they have always had.
    Every command carries BlockCommand.element_field, which is the single seam routing it to an
    element's block array instead of the section's own.

    The add that creates an element holding its blocks stays on list_cmds; this is the surface
    for appending to an element that already exists, which is what keeps a step's detail from
    becoming write-once at creation.
    """
    noun = singular or _singular(field if field != "items" else section)
    id_arg, cap, fcap = f"{noun}Id", _cap(noun), _cap(element_field)
    return (
        AddBlockCommand(name=f"add{cap}{fcap}",
                        description=f"add blocks to {_a(noun)} {noun}'s {element_field}",
                        section=section, field=field, element_field=element_field,
                        args=(_text(id_arg),
                              _array("blocks", content=BLOCK_ARRAY,
                                     description="the blocks to add, each naming its own kind"),
                              _INDEX, _PRECEDING),
                        legal_in=legal_in),
        RemoveBlockCommand(name=f"remove{cap}{fcap}",
                           description=f"remove a block from {_a(noun)} {noun}'s {element_field}",
                           section=section, field=field, element_field=element_field,
                           args=(_text(id_arg), _text("blockId")), legal_in=legal_in),
        ReorderBlockCommand(name=f"reorder{cap}{fcap}",
                            description=f"move a block in {_a(noun)} {noun}'s {element_field} to an " +
                                        f"anchored position (precedingId guards a stale read)",
                            section=section, field=field, element_field=element_field,
                            args=(_text(id_arg), _text("blockId"), _integer("toIndex"), _PRECEDING),
                            legal_in=legal_in),
    )


def transition_cmd(name: str, description: str, *, legal_in: tuple[str, ...] | None = None,
                   event: str | None = None, agency: str = "agent",
                   requires: tuple[tuple[str, str], ...] = (),
                   guards: tuple[ChildStateGuard, ...] = (),
                   parent_guards: tuple[ParentStateGuard, ...] = (),
                   holds: tuple[ParentHold, ...] = (),
                   link_guards: tuple[LinkGuard, ...] = ()) -> CommandSpec:
    """A page-status TRANSITION command whose `description` carries the edge as 'from -> to'. A written
    '->' is substituted once to the arrow glyph '→', which the edge is then split on. The dest is the
    first word after the arrow - a trailing parenthetical is ignored (so 'a -> b (note)' resolves to
    b) - and is NOT overridable; it names the destination status. The source is the text before the
    arrow, which `legal_in` overrides (for a multi-source edge, or one whose 'from' is prose rather
    than a status name). `event` defaults to `name` (every transition fires an event of its own name)."""
    description = description.replace("->", "→")
    before, arrow, after = description.partition("→")
    words = after.split()
    if not arrow or not words:
        raise ValueError(f"transition_cmd({name!r}): description must read 'from -> to', got {description!r}")
    sources = tuple(legal_in) if legal_in is not None else (before.strip(),)
    return TransitionCommand(name=name, description=description, event=event or name, dest=words[0],
                             legal_in=sources, agency=agency, requires=requires, guards=guards,
                             parent_guards=parent_guards, holds=holds, link_guards=link_guards)


def transition_on_add_cmd(name: str, t_description: str, *, legal_in: tuple[str, ...] | None = None, section: str,
                 field: str, add_args: tuple[ArgSpec, ...], description: str = "", event: str | None = None,
                 agency: str = "agent", requires: tuple[tuple[str, str], ...] = (),
                 guards: tuple[ChildStateGuard, ...] = (),
                 parent_guards: tuple[ParentStateGuard, ...] = (),
                 holds: tuple[ParentHold, ...] = (),
                 link_guards: tuple[LinkGuard, ...] = ()) -> CommandSpec:
    """A COMPOUND that atomically adds an element to a list field AND fires a page transition.
    `t_description` carries the edge as 'from -> to'. The outer command owns
    the FSM edge (event/source/dest/agency) and its args; its single step is the add, declaring
    `add_args` and mapping them same-named onto the new element."""
    t_description = t_description.replace("->", "→")
    before, arrow, after = t_description.partition("→")
    words = after.split()
    if not arrow or not words:
        raise ValueError(f"transition_on_add_cmd({name!r}): t_description must read 'from -> to', got {t_description!r}")
    sources = tuple(legal_in) if legal_in is not None else (before.strip(),)
    return CompoundCommand(
        name=name, description=f"{description} ({t_description})", event=event or name, dest=words[0],
        legal_in=sources, agency=agency, args=add_args, requires=requires, guards=guards,
        parent_guards=parent_guards, holds=holds, link_guards=link_guards,
        steps=(AddElementCommand(name=f"_{name}Add", section=section, field=field, args=add_args,
                                 element_map=_same_named(add_args)),),
    )


def add_link_cmd(*, legal_in: tuple[str, ...] | None = None) -> CommandSpec:
    """The universal reference-link authoring command: add an outgoing typed edge (this --role--> toId)
    to Page.links. Added to every authorable page type's command surface, so linking is discoverable as
    a page command and not only through the separate top-level `link` tool. No requires, and legal in
    every non-terminal status; in a terminal status only when `legal_in` names it - the opt-in a type
    whose only status is terminal uses. The store's _check_link precheck enforces the cross-page rules
    shared with link_page, before the pure core appends."""
    return AddLinkCommand(
        name="addLink",
        description="add a typed reference link from this page to another (this --role--> toId)",
        args=(_text("toId", description="the target page id to link to"),
              _text("role", description="the edge role, e.g. depends-on / relates-to")),
        legal_in=legal_in,
    )


def set_title_cmd(*, legal_in: tuple[str, ...] | None = None) -> CommandSpec:
    """The universal page-rename authoring command: set this page's title - an alias for the top-level
    renamePage tool, exposed as a page command (like add_link_cmd's addLink) so a title can be fixed in
    the same authoring surface (describeMutations / mutatePageBatch) as the content it describes. Added to
    every authorable page type EXCEPT the command-less toc. No requires, and legal in every non-terminal
    status; in a terminal status only when `legal_in` names it, as with all authoring. The pure core sets
    Page.title after rejecting a blank title, exactly as renamePage does."""
    return SetTitleCommand(
        name="setTitle",
        description="set this page's title (an alias for the renamePage operation)",
        args=(_text("title", description="the new page title (must be non-empty)"),),
        legal_in=legal_in,
    )
