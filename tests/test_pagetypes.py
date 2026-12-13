"""Unit tests for registry integrity - the specs must be internally consistent.

The generic, parametrized structural invariants run over BOTH the production types and the
hand-authored test registry (TEST_REGISTRY) - every page type, production or fixture, must be
well-formed. The production side is named from the page-type modules rather than read out of
REGISTRY, which test mode empties, and `test_production_types_are_exactly_the_registered_ones`
keeps that hand-written list honest. The content-specific assertions further down pin to the test
fixtures (src.testtypes), so enriching a production type never breaks them.
"""

from dataclasses import replace
from textwrap import dedent

import pytest

from src.commands import create_page, first_allowed_status, is_field_setter, legal_commands
from src.errors import ValidationError
from src.pagetypes.core.specs import (
    ADD_BLOCK,
    ADD_ELEMENT,
    ADD_LINK,
    COMPOUND,
    ELEMENT_TRANSITION,
    INLINE_RUNS,
    INLINE_RUN_GRID,
    INLINE_RUN_LISTS,
    REORDER_BLOCK,
    REORDER_ELEMENT,
    REMOVE_BLOCK,
    REMOVE_ELEMENT,
    SCALAR,
    SET_ELEMENT_FIELD,
    SET_PROSE,
    SET_SCALAR,
    SET_TITLE,
    TABLE_ALIGN,
    TRANSITION,
    BLOCKS,
    BLOCK_ARRAY,
    LIST,
    PROSE,
    ElementFSMSpec,
    FSMSpec,
    ParentHold,
    RefCheck,
    WorkspaceGuidanceSpec,
    status_guidance,
)
from src.pagetypes.core.args import BlockKindSpec, _array, _boolean, _code_block, _divider_block, _heading_runs, _heading_text, _integer, _list_block, _paragraph_runs, _paragraph_text, _quote_block, _table_block, _text, standard_blocks
from src.pagetypes.core.commands import (
    AddBlockCommand,
    AddElementCommand,
    AddLinkCommand,
    BlockCommand,
    CompoundCommand,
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
    add_link_cmd,
    blocks_cmds,
    element_blocks_cmds,
    list_cmds,
    set_prose_cmd,
    set_scalar_cmd,
    set_title_cmd,
    transition_cmd,
    transition_on_add_cmd,
)
from src.pagetypes.core.fields import (
    ElementBlocksSpec,
    FieldSpec,
    SectionSpec,
    _blocks,
    _list,
    _prose,
    block_element_fields,
    get_element_blocks,
)
from src.pagetypes.core.pagetype import (
    element_fsm_sites,
    PageType,
    initial_sections,
    get_pagetype_command,
    get_pagetype_field,
)
from src.pagetypes.core.validation import (
    collect_ref_ids,
    validate_block,
    validate_blocks,
    validate_inline_content,
    validate_pagetype_field_setters,
    validate_table,
    validate_field_spec,
    validate_fsm_spec,
    validate_page_type,
    validate_page_types,
    validate_pagetype_block_args,
    validate_pagetype_fixed_fields,
    validate_pagetype_setter_descriptions,
)
from src.pagetypes._registry import get_page_type
from src.pagetypes import _stage_guidance, _stage_guidance_speckit
from src.pagetypes.agent_plan import _AGENT_PLAN
from src.pagetypes.architecture import _ARCHITECTURE
from src.pagetypes.bug_report import _BUG_REPORT
from src.pagetypes.decision_record import _DECISION_RECORD
from src.pagetypes.document import _DOCUMENT
from src.pagetypes.epic import _EPIC
from src.pagetypes.feature import (
    _FEATURE_BRIEF,
    _FEATURE_SPEC,
    _IMPLEMENTATION_PLAN,
    _TESTING_PLAN,
)
from src.pagetypes.simple_change import _SIMPLE_CHANGE
from src.pagetypes.spike import _SOLUTION_INVESTIGATION, _SPIKE
from src.pagetypes.speckit_bug import _SPECKIT_BUG
from src.pagetypes.speckit_idea import _SPECKIT_IDEA
from src.pagetypes.speckit_spec import _SPECKIT_SPEC, _SPECKIT_TASKS
from src.pagetypes.toc import _TOC
from src.testtypes import TEST_REGISTRY

_STANDARD_BLOCK_HELPERS = {
    "paragraph": _paragraph_runs, "heading": _heading_runs, "code": _code_block, "list": _list_block,
    "quote": _quote_block, "table": _table_block, "divider": _divider_block,
}


def _kinds(*names: str) -> tuple[BlockKindSpec, ...]:
    """A field vocabulary from bare kind names - resolves each to its standard-kind helper."""
    return tuple(_STANDARD_BLOCK_HELPERS[name]() for name in names)


# The production types named from their own modules rather than read out of REGISTRY: entering test
# mode empties that map, and these invariants must keep covering production all the same.
PRODUCTION_TYPES = {page_type.tag: page_type for page_type in (
    _ARCHITECTURE, _DECISION_RECORD, _BUG_REPORT, _SIMPLE_CHANGE, _FEATURE_BRIEF, _FEATURE_SPEC,
    _IMPLEMENTATION_PLAN, _TESTING_PLAN, _EPIC, _AGENT_PLAN, _SPIKE, _SOLUTION_INVESTIGATION,
    _SPECKIT_IDEA, _SPECKIT_SPEC, _SPECKIT_TASKS, _SPECKIT_BUG, _DOCUMENT, _TOC,
)}

# Structural invariants must hold for EVERY page type - production and hand-authored fixture alike.
ALL_TYPES = {**PRODUCTION_TYPES, **TEST_REGISTRY}

# Commands that target a real section.field
CONTENT_TARGETING = {
    SET_SCALAR, SET_PROSE, ADD_ELEMENT, SET_ELEMENT_FIELD, ELEMENT_TRANSITION,
    REORDER_ELEMENT, REORDER_BLOCK, REMOVE_ELEMENT, ADD_BLOCK, REMOVE_BLOCK,
}
# Commands that edit a `blocks` field (must target a BLOCKS field). reorder_block belongs here;
# reorder_element (its list-field twin) does not - it targets a LIST field.
BLOCK_TARGETING = {ADD_BLOCK, REMOVE_BLOCK, REORDER_BLOCK}
# List-element commands whose element_map fields must be declared on the (LIST) field
ELEMENT_MAPPING = {ADD_ELEMENT, SET_ELEMENT_FIELD, ELEMENT_TRANSITION}


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_fsm_is_well_formed(tag: str):
    page_type = ALL_TYPES[tag]
    fsm = page_type.fsm
    assert fsm.initial in fsm.states
    # The status transition table is DERIVED from the type's transition/compound commands,
    # and PageType.__post_init__ writes it onto the fsm.
    for _event, source, dest, agency in page_type.fsm.transitions:
        assert source in fsm.states, f"{tag}: transition source {source} not a state"
        assert dest in fsm.states, f"{tag}: transition dest {dest} not a state"
        assert agency in {"agent", "human", "either"}


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_transition_commands_declare_source_and_dest(tag: str):
    """The single-home rule: every transition/compound command declares its source status(es) via
    legal_in and a real destination via dest, and no command maps one event to two different dests."""
    page_type = ALL_TYPES[tag]
    states = set(page_type.fsm.states)
    event_dests: dict[str, str] = {}
    for command in page_type.commands:
        if command.kind in (TRANSITION, COMPOUND) and command.event is not None:
            assert command.legal_in, f"{tag}.{command.name} has no legal_in source status(es)"
            assert command.dest in states, f"{tag}.{command.name} dest {command.dest} not a status"
            for source in command.legal_in:
                assert source in states, f"{tag}.{command.name} source {source} not a status"
            prior = event_dests.setdefault(command.event, command.dest)
            assert prior == command.dest, \
                f"{tag}: event {command.event} maps to two dests ({prior}, {command.dest})"


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_content_commands_target_real_fields(tag: str):
    page_type = ALL_TYPES[tag]
    for command in page_type.commands:
        if command.kind in CONTENT_TARGETING:
            field_spec = get_pagetype_field(page_type, command.section, command.field)
            assert field_spec is not None, f"{tag}.{command.name} targets missing {command.section}.{command.field}"
            if command.kind in ELEMENT_MAPPING:
                # every mapped element field must be declared on the list field
                assert field_spec.kind == LIST
                for element_field, _arg in command.element_map:
                    assert element_field in field_spec.element_fields


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_transition_commands_reference_real_events(tag: str):
    page_type = ALL_TYPES[tag]
    events = {event for event, *_ in page_type.fsm.transitions}
    for command in page_type.commands:
        if command.kind in (TRANSITION, COMPOUND) and command.event is not None:
            assert command.event in events, f"{tag}.{command.name} fires unknown event {command.event}"


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_initial_sections_cover_every_field(tag: str):
    page_type = ALL_TYPES[tag]
    sections = initial_sections(page_type)
    for section in page_type.sections:
        assert section.key in sections
        for field_spec in section.fields:
            if field_spec.web_only:
                assert field_spec.key not in sections[section.key]
            else:
                assert field_spec.key in sections[section.key]


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_requires_reference_real_fields(tag: str):
    """Every required-content precondition must point at a field the page type actually has."""
    page_type = ALL_TYPES[tag]
    for command in page_type.commands:
        if not isinstance(command, StatusTransitionCommand):
            continue
        for section_key, field_key in command.requires:
            assert get_pagetype_field(page_type, section_key, field_key) is not None, (
                f"{tag}.{command.name} requires missing field {section_key}.{field_key}"
            )


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_element_transitions_reference_real_element_events(tag: str):
    """An element-transition command must fire an event on a field that has an element FSM."""
    page_type = ALL_TYPES[tag]
    for command in page_type.commands:
        if command.kind == ELEMENT_TRANSITION:
            field_spec = get_pagetype_field(page_type, command.section, command.field)
            assert field_spec is not None and field_spec.element_fsm is not None, (
                f"{tag}.{command.name} drives an element FSM on a field that has none"
            )
            events = {event for event, *_ in field_spec.element_fsm.transitions}
            assert command.event in events, f"{tag}.{command.name} fires unknown element event {command.event}"


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_block_commands_target_blocks_fields(tag: str):
    """add/set/move/remove-block commands must target a `blocks` field - or, when element-scoped, a
    `list` field declaring that element field as block-bearing, for a kind that field accepts."""
    page_type = ALL_TYPES[tag]
    for command in page_type.commands:
        if command.kind not in BLOCK_TARGETING:
            continue
        field_spec = get_pagetype_field(page_type, command.section, command.field)
        if command.element_field is None:
            assert field_spec is not None and field_spec.kind == BLOCKS, (
                f"{tag}.{command.name} targets {command.section}.{command.field}, which is not a blocks field"
            )
            continue
        assert field_spec is not None and field_spec.kind == LIST, (
            f"{tag}.{command.name} is element-scoped but {command.section}.{command.field} is not a list field"
        )
        element_blocks = get_element_blocks(field_spec, command.element_field)
        assert element_blocks is not None, (
            f"{tag}.{command.name} targets element field {command.element_field}, "
            f"which {command.section}.{command.field} does not declare as block-bearing"
        )
        # The kind is data in the argument now, so what a command may write is the vocabulary
        # its block argument carries - which must be exactly the element field's declaration.
        accepted = [block.kind for block in element_blocks.block_kinds]
        for arg in command.args:
            if arg.block_kinds is None:
                continue
            assert [block.kind for block in arg.block_kinds] == accepted, (
                f"{tag}.{command.name} accepts {[block.kind for block in arg.block_kinds]}, but "
                f"{command.element_field} declares {accepted}"
            )


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_every_ordered_field_has_a_reorder_command(tag: str):
    """The 'extend to all fields' contract: every list field exposes a reorder_element command,
    every blocks field a reorder_block command, and every block-bearing element field its own
    element-scoped reorder_block - each targeting that exact field."""
    page_type = ALL_TYPES[tag]
    # An element-scoped reorder belongs to its element field, not to the list field it sits on.
    reorder_kind_by_target = {
        (command.section, command.field): command.kind
        for command in page_type.commands
        if isinstance(command, ReorderElementCommand)
        or (isinstance(command, ReorderBlockCommand) and command.element_field is None)
    }
    element_block_reorders = {
        (command.section, command.field, command.element_field)
        for command in page_type.commands
        if isinstance(command, ReorderBlockCommand) and command.element_field is not None
    }
    for section in page_type.sections:
        for field_spec in section.fields:
            target = (section.key, field_spec.key)
            if field_spec.kind == LIST:
                assert reorder_kind_by_target.get(target) == REORDER_ELEMENT, \
                    f"{tag}.{section.key}.{field_spec.key} (list) has no reorder_element command"
                for element_field in block_element_fields(field_spec):
                    assert (*target, element_field) in element_block_reorders, (
                        f"{tag}.{section.key}.{field_spec.key}.{element_field} (element blocks) "
                        f"has no reorder_block command"
                    )
            elif field_spec.kind == BLOCKS:
                assert reorder_kind_by_target.get(target) == REORDER_BLOCK, \
                    f"{tag}.{section.key}.{field_spec.key} (blocks) has no reorder_block command"


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_every_add_command_supports_positioned_insert(tag: str):
    """Every top-level add_element / add_block command accepts the optional index + precedingId
    (internal compound sub-steps like the flow's _addCommit are append-only and not surfaced here)."""
    page_type = ALL_TYPES[tag]
    for command in page_type.commands:
        if command.kind in (ADD_ELEMENT, ADD_BLOCK):
            arg_names = {arg.name for arg in command.args}
            assert {"index", "precedingId"} <= arg_names, \
                f"{tag}.{command.name} lacks positioned-insert args (index, precedingId)"


def test_list_cmds_threads_ref_check_onto_the_add_only():
    """Only the add carries the check: the remove and reorder name an element already on this
    page. `singular=` keeps the derived noun off the plural rule's 'dispatche'."""
    from src.pagetypes.core.args import ArgSpec
    from src.pagetypes.core.specs import RefCheck
    from src.pagetypes.core.commands import list_cmds
    ref = RefCheck(arg="workstreamId", scope="parent", section="workstreams", field="items")
    add, remove, reorder = list_cmds("dispatches", singular="dispatch",
                                     add_args=(ArgSpec("workstreamId"),), ref_check=ref)
    assert (add.name, remove.name, reorder.name) == ("addDispatch", "removeDispatch", "reorderDispatch")
    assert add.ref_check is ref


@pytest.mark.parametrize("tag", list(ALL_TYPES))
def test_field_setter_description_is_short_and_not_the_instruction(tag: str):
    """A field setter carries a short line saying what it sets, never its field's authoring
    instruction - that text lives once on the FieldSpec and reaches an agent through the `sections`
    listing and the `instruction` key of a `next` field edge."""
    page_type = ALL_TYPES[tag]
    for command in page_type.commands:
        if is_field_setter(command):
            field_spec = get_pagetype_field(page_type, command.section, command.field)
            assert field_spec is not None, f"{tag}.{command.name} targets a missing field"
            assert command.description, f"{tag}.{command.name} has no description"
            assert "\n" not in command.description, f"{tag}.{command.name} description is multi-line"
            assert command.description != field_spec.description, (
                f"{tag}.{command.name} still carries the {command.section}.{command.field} instruction"
            )


def _drift_type(setter_description: str, field_description: str):
    """A one-setter page type whose setter and field descriptions are both caller-controlled, so a
    test can pick which branch of the field-setter validation fires."""
    from src.pagetypes.core.args import _text
    from src.pagetypes.core.specs import FSMSpec
    from src.pagetypes.core.fields import SectionSpec, _prose
    from src.pagetypes.core.pagetype import PageType
    return PageType(
        tag="xtest-drift", name="Drift", description="ad-hoc",
        sections=(SectionSpec("summary", "Summary",
                              (_prose("body", description=field_description),)),),
        commands=(SetProseCommand(name="setSummary", description=setter_description,
                                  section="summary", field="body", args=(_text(),)),),
        fsm=FSMSpec(name="XDrift", initial="active", states=("active",)),
    )


def test_field_setter_with_an_empty_description_is_rejected():
    # The factories used to pass "" and rely on the mirror; nothing may ship description-less now.
    assert validate_pagetype_setter_descriptions(_drift_type("", "line one\nline two"))


def test_field_setter_with_a_multiline_description_is_rejected():
    # An authoring instruction is a wrapped multi-line block; a setter takes one short line.
    assert validate_pagetype_setter_descriptions(_drift_type("line one\nline two", "line one\nline two"))


def test_field_setter_repeating_a_single_line_field_instruction_is_rejected():
    # The equality branch, which is the only thing that catches a one-line instruction.
    assert validate_pagetype_setter_descriptions(_drift_type("the whole instruction", "the whole instruction"))


def test_field_setter_targeting_an_unknown_field_is_still_rejected():
    # The pre-existing check must survive the guard rewrite it sat beside.
    from src.pagetypes.core.args import _text
    from src.pagetypes.core.specs import FSMSpec
    from src.pagetypes.core.fields import SectionSpec, _prose
    from src.pagetypes.core.pagetype import PageType
    ghost = PageType(
        tag="xtest-ghost", name="Ghost", description="ad-hoc",
        sections=(SectionSpec("summary", "Summary", (_prose("body", description="x"),)),),
        commands=(SetProseCommand(name="setGhost", description="set the ghost",
                                  section="summary", field="missing", args=(_text(),)),),
        fsm=FSMSpec(name="XGhost", initial="active", states=("active",)),
    )
    assert any("unknown field" in error for error in validate_pagetype_setter_descriptions(ghost))


# ============================================================================
# content-specific assertions - pinned to the hand-authored fixtures (src.testtypes),
# so enriching a production type never breaks them.
# ============================================================================
BLK = get_page_type("test-blocks")     # the full blocks / inline-run surface
CHILD = get_page_type("test-child")    # element-FSM lists + a blocks decisions field
LIFE = get_page_type("test-lifecycle")


def test_blocks_fixture_has_full_block_surface():
    """A blocks field's whole surface is three commands, whatever its vocabulary. The fixture
    accepts every standard kind and still declares exactly one add."""
    names = {command.name for command in BLK.commands}
    assert {"addBody", "reorderBlock", "removeBlock", "addLink", "setTitle"} == names


def test_add_link_on_every_authorable_type_but_not_toc():
    # add_link_cmd() is added to every authorable production page type; the command-less toc is the
    # sole exception - it has no authoring surface at all, so it must NOT carry addLink.
    for tag, page_type in PRODUCTION_TYPES.items():
        command = get_pagetype_command(page_type, "addLink")
        if tag == "toc":
            assert command is None, "toc cannot be authored - it must not carry addLink"
        else:
            assert command is not None and command.kind == ADD_LINK, f"{tag} is missing addLink"
    # a single `active` state, no transitions
    assert BLK.fsm.initial == "active" and BLK.fsm.transitions == ()


def test_set_title_on_every_authorable_type_but_not_toc():
    # set_title_cmd() - the universal rename alias - is added to every authorable production page type
    # alongside addLink; the command-less toc is the sole exception with no authoring surface.
    for tag, page_type in PRODUCTION_TYPES.items():
        command = get_pagetype_command(page_type, "setTitle")
        if tag == "toc":
            assert command is None, "toc cannot be authored - it must not carry setTitle"
        else:
            assert command is not None and command.kind == SET_TITLE, f"{tag} is missing setTitle"


def test_add_link_and_set_title_take_an_optional_legal_in():
    # A type whose only status is terminal opts these two back in, as it does its content commands.
    assert add_link_cmd().legal_in is None
    assert set_title_cmd().legal_in is None
    assert add_link_cmd(legal_in=("active",)).legal_in == ("active",)
    assert set_title_cmd(legal_in=("active",)).legal_in == ("active",)


def test_reorder_split_into_two_kinds_with_anchored_args():
    # The list-field and blocks-field reorders are two parallel kinds; both carry (id, toIndex, precedingId).
    child_names = {command.name for command in CHILD.commands}
    assert "reorderStep" in child_names and "moveStep" not in child_names and "reorderSteps" not in child_names
    assert get_pagetype_command(CHILD, "reorderStep").kind == REORDER_ELEMENT
    assert [arg.name for arg in get_pagetype_command(CHILD, "reorderStep").args] == ["stepId", "toIndex", "precedingId"]
    assert get_pagetype_command(BLK, "reorderBlock").kind == REORDER_BLOCK
    assert [arg.name for arg in get_pagetype_command(BLK, "reorderBlock").args] == ["blockId", "toIndex", "precedingId"]


def test_blocks_body_is_an_inline_run_blocks_field():
    """The kind is data in the argument now, so the paragraph's inline-run shape is reached
    through the field's vocabulary rather than through a per-kind command."""
    field = get_pagetype_field(BLK, "body", "body")
    assert field.kind == BLOCKS
    add = get_pagetype_command(BLK, "addBody")
    assert add.kind == ADD_BLOCK and add.args[0].content == BLOCK_ARRAY
    paragraph = next(block for block in field.block_kinds if block.kind == "paragraph")
    assert paragraph.body_args[0].content == INLINE_RUNS


def test_element_fsms_declare_checkmark_done():
    """The checkbox mapping lives on the element FSM (ElementFSMSpec): checkmark_done names the [x]
    state, `initial` is the [ ] state, and an element FSM without checkmark_done renders no box. A
    page-status FSMSpec has no checkmark_done at all - page statuses are never checkboxes."""
    step_fsm = get_pagetype_field(CHILD, "steps", "items").element_fsm
    check_fsm = get_pagetype_field(CHILD, "checks", "items").element_fsm
    question_fsm = get_pagetype_field(LIFE, "questions", "items").element_fsm
    assert step_fsm.checkmark_done == "done"         # initial "todo" -> [ ], "done" -> [x]
    assert check_fsm.checkmark_done == "passed"      # "pending" -> [ ], "passed" -> [x], "failed" -> no box
    assert question_fsm.checkmark_done is None       # open/answered render without a box
    assert not hasattr(LIFE.fsm, "checkmark_done")   # a page-status FSM is not a checkbox FSM


def test_auto_children_are_specs_and_pinned_detection():
    from src.pagetypes.core.specs import AutoChildSpec
    from src.pagetypes._registry import is_auto_child_type
    # auto_children are AutoChildSpec instances naming the pinned child types (the test-child fixture)
    assert all(isinstance(spec, AutoChildSpec) for spec in LIFE.auto_children)
    assert {spec.type for spec in LIFE.auto_children} == {"test-child"}
    # is_auto_child_type: true for a declared auto-child; false otherwise, for a childless type, or None
    assert is_auto_child_type(LIFE, "test-child") is True
    assert is_auto_child_type(LIFE, "test-fields") is False
    assert is_auto_child_type(CHILD, "test-child") is False
    assert is_auto_child_type(None, "test-child") is False


# --- inline-run grammar validation (pure, not tied to any page type) ---------
def test_validate_inline_runs_accepts_the_run_grammar():
    validate_inline_content(INLINE_RUNS, [
        "plain",
        {"text": "bold", "bold": True},
        {"text": "linked", "href": "https://x"},
        {"code": "x = 1"},
        {"ref": "architecture:abc"},
    ])


def test_validate_inline_runs_rejects_markdown_in_a_text_run():
    with pytest.raises(ValidationError):
        validate_inline_content(INLINE_RUNS, ["**bold**"])            # bare string
    with pytest.raises(ValidationError):
        validate_inline_content(INLINE_RUNS, [{"text": "a **bold** b"}])  # inside a text run


@pytest.mark.parametrize("text", ["say `now` please", "`a` and `b`"])
def test_balanced_backticks_are_allowed_in_a_text_run(text):
    validate_inline_content(INLINE_RUNS, [
        text,
        {"text": text},
        {"text": text, "bold": True},
        {"text": text, "href": "https://x"},
    ])


@pytest.mark.parametrize("text", ["a stray ` here", "`a` and ` b"])
def test_unbalanced_backticks_are_rejected_in_a_text_run(text):
    for run in (text, {"text": text}, {"text": text, "bold": True}):
        with pytest.raises(ValidationError, match="Unbalanced backticks"):
            validate_inline_content(INLINE_RUNS, [run])


@pytest.mark.parametrize("text", ["``doubled``", "```", "```\nfence\n```", "``````"])
def test_adjacent_backticks_are_rejected_in_a_text_run(text):
    for run in (text, {"text": text}, {"text": text, "bold": True}):
        with pytest.raises(ValidationError, match="Adjacent backticks"):
            validate_inline_content(INLINE_RUNS, [run])


def test_backticks_balance_within_a_run_not_across_runs():
    with pytest.raises(ValidationError, match="Unbalanced backticks"):
        validate_inline_content(INLINE_RUNS, ["say `", {"text": "now`", "bold": True}])


@pytest.mark.parametrize("text", ["`**kwargs`", "`[a](b)`"])
def test_markdown_tokens_stay_rejected_between_backticks(text):
    with pytest.raises(ValidationError, match="Markdown syntax"):
        validate_inline_content(INLINE_RUNS, [text])


def test_a_code_run_is_not_checked_for_balance():
    validate_inline_content(INLINE_RUNS, [{"code": "x`y"}, {"code": "```"}])


def test_validate_inline_runs_rejects_malformed_runs():
    with pytest.raises(ValidationError):
        validate_inline_content(INLINE_RUNS, [{"ref": "x", "text": "y"}])   # ref must stand alone
    with pytest.raises(ValidationError):
        validate_inline_content(INLINE_RUNS, [{"text": "x", "bogus": 1}])   # unknown key
    with pytest.raises(ValidationError):
        validate_inline_content(INLINE_RUNS, [123])                         # not a run


def test_validate_run_lists_and_grid_and_align():
    validate_inline_content(INLINE_RUN_LISTS, [["a"], [{"text": "b", "italic": True}]])
    validate_inline_content(INLINE_RUN_GRID, [[["r0c0"], ["r0c1"]]])
    validate_inline_content(TABLE_ALIGN, ["left", "center", "right", None])
    with pytest.raises(ValidationError):
        validate_inline_content(TABLE_ALIGN, ["middle"])


def test_validate_table_width_consistency():
    validate_table(["h0", "h1"], [["a", "b"], ["c", "d"]], ["left", None])
    with pytest.raises(ValidationError):
        validate_table(["h0", "h1"], [["a"]], None)                 # row too narrow
    with pytest.raises(ValidationError):
        validate_table(["h0", "h1"], [["a", "b"]], ["left"])        # align width mismatch


def test_collect_ref_ids_across_shapes():
    # INLINE_RUNS: refs are gathered; non-ref runs (str/text/code) are ignored.
    assert collect_ref_ids(INLINE_RUNS, ["x", {"ref": "a:1"}, {"text": "t"}, {"code": "c"}]) == ["a:1"]
    # INLINE_RUN_LISTS: list items / quote paragraphs / table header cells.
    assert collect_ref_ids(INLINE_RUN_LISTS, [["x", {"ref": "a:1"}], [{"ref": "a:2"}]]) == ["a:1", "a:2"]
    # INLINE_RUN_GRID: table rows of cells.
    assert collect_ref_ids(INLINE_RUN_GRID, [[[{"ref": "a:1"}], ["x"]], [[{"ref": "a:2"}]]]) == ["a:1", "a:2"]
    # TABLE_ALIGN carries no runs; and a non-string ref is ignored (left for grammar validation).
    assert collect_ref_ids(TABLE_ALIGN, ["left", "center"]) == []
    assert collect_ref_ids(INLINE_RUNS, [{"ref": 123}]) == []


# --- FSMSpec.status_guidance --------------------------------------------------
def test_status_guidance_normalizes_authored_text():
    # Authored as an indented block; it must arrive as written, wrap breaks kept.
    spec = FSMSpec(name="G", initial="a", states=("a", "b"),
                   status_guidance=(("b", "\n    line one\n    line two\n  "),))
    assert status_guidance(spec, "b") == "line one\nline two"


def test_status_guidance_returns_none_for_undeclared_state():
    # None rather than "", so the caller can tell undeclared from empty.
    spec = FSMSpec(name="G", initial="a", states=("a", "b"),
                   status_guidance=(("b", "some guidance"),))
    assert status_guidance(spec, "a") is None


def test_status_guidance_rejects_unknown_status():
    # A typo in a status name is reported by the validator, not silently never appearing.
    fsm = FSMSpec(name="G", initial="a", states=("a",), status_guidance=(("nope", "x"),))
    assert any("unknown status" in error for error in validate_fsm_spec(fsm))


def test_status_guidance_rejects_duplicate_status():
    fsm = FSMSpec(name="G", initial="a", states=("a",),
                  status_guidance=(("a", "x"), ("a", "y")))
    assert any("twice" in error for error in validate_fsm_spec(fsm))


def test_terminal_states_rejects_unknown_status():
    fsm = FSMSpec(name="G", initial="a", states=("a",), terminal_states=("a", "nope"))
    assert "G: terminal_states names unknown status 'nope'." in validate_fsm_spec(fsm)


def test_terminal_states_rejects_duplicate_status():
    fsm = FSMSpec(name="G", initial="a", states=("a",), terminal_states=("a", "a"))
    assert "G: terminal_states names 'a' twice." in validate_fsm_spec(fsm)


def test_a_status_with_no_way_out_must_be_declared_terminal():
    fsm = FSMSpec(name="G", initial="a", states=("a", "b"), transitions=(("go", "a", "b", "agent"),))
    assert validate_fsm_spec(fsm) == ["G: status 'b' has no way out but is not in terminal_states."]
    declared = FSMSpec(name="G", initial="a", states=("a", "b"), transitions=(("go", "a", "b", "agent"),),
                       terminal_states=("b",))
    assert validate_fsm_spec(declared) == []


def test_a_self_loop_is_no_way_out():
    fsm = FSMSpec(name="G", initial="a", states=("a", "b"),
                  transitions=(("go", "a", "b", "agent"), ("stay", "b", "b", "agent")))
    assert validate_fsm_spec(fsm) == ["G: status 'b' has no way out but is not in terminal_states."]


def test_a_terminal_status_may_keep_a_way_out():
    # A finished status that can be reopened is declared terminal by hand; the check accepts it.
    fsm = FSMSpec(name="G", initial="a", states=("a", "b"), terminal_states=("b",),
                  transitions=(("close", "a", "b", "agent"), ("reopen", "b", "a", "agent")))
    assert validate_fsm_spec(fsm) == []


def test_every_production_guidance_text_comes_from_the_stage_guidance_module():
    # A page-type module declaring its own inline text is the thing this rules out: the
    # constants are normalized here the same way FSMSpec normalizes what it is handed.
    constants = {dedent(value.strip("\n")).rstrip()
                 for module in (_stage_guidance, _stage_guidance_speckit)
                 for name, value in vars(module).items()
                 if name.isupper() and isinstance(value, str)}
    declared = [(tag, state, text)
                for tag, page_type in PRODUCTION_TYPES.items()
                for state, text in page_type.fsm.status_guidance]
    assert declared, "no production page type declares stage guidance"
    for tag, state, text in declared:
        assert text in constants, f"{tag}.{state} guidance is not a stage guidance constant"


# --- A block kind's declared vocabulary ---------------------------------------
def test_block_kind_spec_resolves_body_args():
    # A kind carries its own body args; the same kind name can mean a different body in a different
    # field, which is what a per-field override is.
    assert _code_block().body_args == (_text("language"), _text("source"))
    override = BlockKindSpec("paragraph", body_args=(_text(),))
    assert override.body_args == (_text(),)
    assert override.body_args != _paragraph_runs().body_args


def test_block_kind_spec_rejects_a_bad_declaration():
    # Every kind declares its own args - there is no shared table to fall back on - and a custom
    # kind like `decision` is defined exactly by declaring them.
    with pytest.raises(TypeError):
        BlockKindSpec("decision")                        # body_args is required
    custom = BlockKindSpec("decision", body_args=(_text("questionId"), _text()))
    assert custom.body_args == (_text("questionId"), _text())
    assert any("non-empty name" in error
               for error in validate_field_spec(_blocks("body", block_kinds=(BlockKindSpec("", body_args=()),))))


def test_block_kind_helpers():
    # Each helper builds a BlockKindSpec with the exact standard body args, so it is a drop-in for
    # the old per-kind table. Asserted against explicit expected args (not a lookup) so the test
    # stands on its own once that table is gone.
    assert _paragraph_runs().kind == "paragraph"
    assert _paragraph_runs().body_args == (_array("inlines", content=INLINE_RUNS),)
    assert _heading_runs().body_args == (_integer("level"), _array("inlines", content=INLINE_RUNS))
    assert _code_block().body_args == (_text("language"), _text("source"))
    assert _list_block().kind == "list"
    assert _list_block().body_args == (_boolean("ordered"), _array("items", content=INLINE_RUN_LISTS))
    assert _quote_block().body_args == (_array("paragraphs", content=INLINE_RUN_LISTS),)
    assert _table_block().body_args == (_array("header", content=INLINE_RUN_LISTS),
                                    _array("rows", content=INLINE_RUN_GRID),
                                    _array("align", required=False, content=TABLE_ALIGN))
    assert _divider_block().kind == "divider" and _divider_block().body_args == ()
    # The text-only variants: one plain `text` arg (no inline-run shape) in place of `inlines`.
    assert _paragraph_text().body_args == (_text(),)
    assert _heading_text().body_args == (_integer("level"), _text())
    # standard_blocks() is the whole vocabulary, in the canonical order.
    assert [block.kind for block in standard_blocks()] == [
        "paragraph", "heading", "code", "list", "quote", "table", "divider"]
    assert [block.body_args for block in standard_blocks()] == [
        _paragraph_runs().body_args, _heading_runs().body_args, _code_block().body_args,
        _list_block().body_args, _quote_block().body_args, _table_block().body_args, _divider_block().body_args]


def test_field_spec_block_kinds():
    # A blocks field carries exactly the kinds it is declared with, in order. block_kinds is
    # required - the caller passes standard_blocks() for the whole standard vocabulary.
    every = _blocks("body", block_kinds=standard_blocks())
    assert [block.kind for block in every.block_kinds] == [
        "paragraph", "heading", "code", "list", "quote", "table", "divider"]
    restricted = _blocks("body", block_kinds=(_code_block(), _paragraph_runs()))
    assert [block.kind for block in restricted.block_kinds] == ["code", "paragraph"]
    with pytest.raises(TypeError):
        _blocks("body")                                  # block_kinds is required


def test_field_spec_rejects_a_bad_block_vocabulary():
    assert any("only valid on a blocks field" in error
               for error in validate_field_spec(FieldSpec(key="body", kind=PROSE, block_kinds=(_code_block(),))))
    assert any("twice" in error
               for error in validate_field_spec(_blocks("body", block_kinds=(_code_block(), _code_block()))))
    assert any("declares no block kinds" in error
               for error in validate_field_spec(FieldSpec(key="body", kind=BLOCKS, block_kinds=())))


# --- Block-bearing element fields --------------------------------------------
def test_element_blocks_spec_is_hashable():
    # The spec dataclasses are frozen and compared by value, so a declaration that cannot be
    # hashed would break the specs that reach it.
    assert {ElementBlocksSpec("detail", (_code_block(),))} == {ElementBlocksSpec("detail", (_code_block(),))}
    field = FieldSpec(key="items", kind=LIST, element_fields=("text", "detail"),
                      element_blocks=(ElementBlocksSpec("detail", (_code_block(),)),))
    assert len({field, field}) == 1


def test_element_blocks_rejects_a_bad_declaration():
    # Every defect is reported by the validator, not when someone tries to author the field.
    assert any("only valid on a list field" in error for error in validate_field_spec(
        FieldSpec(key="body", kind=PROSE,
                  element_blocks=(ElementBlocksSpec("detail", (_code_block(),)),))))
    assert any("not one of element_fields" in error for error in validate_field_spec(
        FieldSpec(key="items", kind=LIST, element_fields=("text",),
                  element_blocks=(ElementBlocksSpec("nope", (_code_block(),)),))))
    assert any("twice" in error for error in validate_field_spec(
        FieldSpec(key="items", kind=LIST, element_fields=("text", "detail"),
                  element_blocks=(ElementBlocksSpec("detail", (_code_block(),)),
                                  ElementBlocksSpec("detail", (_paragraph_runs(),))))))
    # A field declared to hold blocks but accepting none could never be authored.
    assert any("no block kinds" in error for error in validate_field_spec(
        FieldSpec(key="items", kind=LIST, element_fields=("text", "detail"),
                  element_blocks=(ElementBlocksSpec("detail", ()),))))
    # A block kind carrying an empty name is rejected through the element-blocks path too.
    assert any("non-empty name" in error for error in validate_field_spec(
        FieldSpec(key="items", kind=LIST, element_fields=("text", "detail"),
                  element_blocks=(ElementBlocksSpec("detail", (BlockKindSpec("", body_args=()),)),))))


def test_block_element_fields_names_the_declared_fields():
    field = _list("items", element_fields=("text", "snippet", "detail"),
                  element_blocks=(ElementBlocksSpec("snippet", (_code_block(),)),
                                  ElementBlocksSpec("detail", (_paragraph_runs(),))))
    assert block_element_fields(field) == ("snippet", "detail")     # declared order
    snippet = get_element_blocks(field, "snippet")
    assert snippet is not None and [block.kind for block in snippet.block_kinds] == ["code"]
    assert get_element_blocks(field, "text") is None                 # a scalar element field
    # A list declaring none reports an empty tuple - what keeps every consumer's scalar path intact.
    assert block_element_fields(_list("items", element_fields=("text",))) == ()


def test_validate_block_accepts_one_declared_block():
    validate_block({"kind": "code", "language": "py", "source": "x = 1"}, _kinds("code"))


def test_validate_block_rejects_an_undeclared_kind():
    with pytest.raises(ValidationError, match="not accepted here"):
        validate_block({"kind": "table", "header": [], "rows": []}, _kinds("code"))


def test_validate_block_reads_a_per_field_arg_override():
    """The case the whole vocabulary design exists for: one kind name, two body shapes.

    A field declaring `paragraph` as a plain text arg accepts `text` and rejects the standard
    `inlines`, and a field declaring the standard kind does the reverse. If any consumer read a
    shared table instead of the kind's own args this would pass in one direction only.
    """
    plain = (BlockKindSpec("paragraph", body_args=(_text(),)),)
    validate_block({"kind": "paragraph", "text": "just prose"}, plain)
    with pytest.raises(ValidationError, match="unknown keys"):
        validate_block({"kind": "paragraph", "inlines": ["prose"]}, plain)
    validate_block({"kind": "paragraph", "inlines": ["prose"]}, _kinds("paragraph"))
    with pytest.raises(ValidationError, match="unknown keys"):
        validate_block({"kind": "paragraph", "text": "just prose"}, _kinds("paragraph"))


def test_validate_block_accepts_a_kind_the_standard_table_does_not_know():
    """A custom kind exists only as a name plus declared args - feature-spec's `decision`."""
    decision = (BlockKindSpec("decision", body_args=(_text("questionId"), _text())),)
    validate_block({"kind": "decision", "questionId": "q:1", "text": "we chose X"}, decision)
    with pytest.raises(ValidationError, match="requires 'questionId'"):
        validate_block({"kind": "decision", "text": "we chose X"}, decision)


@pytest.mark.parametrize("block", [
    {"kind": "heading", "level": "2", "inlines": ["Title"]},
    {"kind": "heading", "level": True, "inlines": ["Title"]},
    {"kind": "list", "ordered": "yes", "items": [["a"]]},
    {"kind": "code", "language": "py", "source": 5},
    {"kind": "code", "language": ["py"], "source": "x = 1"},
])
def test_validate_block_type_checks_a_plain_body_arg(block):
    """A body arg is checked the way the same arg on a command is, not only when it holds runs."""
    with pytest.raises(ValidationError, match="must be"):
        validate_block(block, _kinds("heading", "list", "code"))


@pytest.mark.parametrize("text", [5, ["x"], {"a": 1}])
def test_validate_block_type_checks_a_custom_kinds_text_arg(text):
    decision = (BlockKindSpec("decision", body_args=(_text("questionId"), _text())),)
    with pytest.raises(ValidationError, match="must be of type 'string'"):
        validate_block({"kind": "decision", "questionId": "q:1", "text": text}, decision)


def test_validate_blocks_accepts_declared_kinds():
    validate_blocks([{"kind": "code", "language": "py", "source": "x = 1"}], _kinds("code"))
    validate_blocks([], _kinds("code"))                          # an empty array is legal
    validate_blocks(
        [{"kind": "paragraph", "inlines": ["prose ", {"code": "x"}, {"ref": "a:1"}]}],
        _kinds("paragraph", "code"))


def test_validate_blocks_rejects_a_bad_entry():
    with pytest.raises(ValidationError, match="array of blocks"):
        validate_blocks("nope", _kinds("code"))
    with pytest.raises(ValidationError, match="must be an object"):
        validate_blocks(["nope"], _kinds("code"))
    with pytest.raises(ValidationError, match="not accepted here"):
        validate_blocks([{"kind": "table"}], _kinds("code"))
    with pytest.raises(ValidationError, match="unknown keys"):
        validate_blocks([{"kind": "code", "language": "py", "source": "x", "nope": 1}],
                        _kinds("code"))
    with pytest.raises(ValidationError, match="requires 'source'"):
        validate_blocks([{"kind": "code", "language": "py"}], _kinds("code"))
    # The same inline grammar the per-kind command enforced, reached through the same validator.
    with pytest.raises(ValidationError, match="Markdown syntax"):
        validate_blocks([{"kind": "paragraph", "inlines": ["a **bold** word"]}],
                        _kinds("paragraph"))
    # The table width cross-check lives inside the block validator, not on a command.
    with pytest.raises(ValidationError, match="header"):
        validate_blocks([{"kind": "table", "header": [["a"], ["b"]], "rows": [[["1"]]]}],
                        _kinds("table"))


def test_collect_ref_ids_finds_a_ref_inside_a_block():
    # Without this the store's inline-ref precheck cannot see a ref carried inside a block.
    kinds = _kinds("paragraph", "code")
    assert collect_ref_ids(BLOCK_ARRAY, [
        {"kind": "paragraph", "inlines": ["see ", {"ref": "a:1"}]},
        {"kind": "code", "language": "py", "source": "x = 1"},
    ], kinds) == ["a:1"]
    assert collect_ref_ids(BLOCK_ARRAY, "not-a-list", kinds) == []


def test_collect_ref_ids_reads_runs_off_an_overridden_kind():
    """An override moves a kind's runs to a different arg, so reading a shared table would miss them."""
    kinds = (BlockKindSpec("note", body_args=(_array("body", content=INLINE_RUNS),)),)
    assert collect_ref_ids(
        BLOCK_ARRAY, [{"kind": "note", "body": ["see ", {"ref": "a:1"}]}], kinds) == ["a:1"]


def test_collect_ref_ids_without_a_vocabulary_yields_nothing():
    """It runs before grammar validation, so it guesses at nothing and raises at nothing:
    no vocabulary, an undeclared kind and a malformed entry all yield no ids."""
    assert collect_ref_ids(BLOCK_ARRAY, [{"kind": "paragraph", "inlines": [{"ref": "a:1"}]}]) == []
    assert collect_ref_ids(
        BLOCK_ARRAY, [{"kind": "nope", "inlines": [{"ref": "a:1"}]}], _kinds("paragraph")) == []
    assert collect_ref_ids(BLOCK_ARRAY, ["nope", 7, None], _kinds("paragraph")) == []


def _arg_names(command):
    return tuple(arg.name for arg in command.args)


def test_list_cmds_adds_an_optional_blocks_arg_per_declared_field():
    steps = _list("items", element_fields=("text", "detail"),
                  element_blocks=(ElementBlocksSpec("detail", (_paragraph_runs(), _code_block())),))
    add, _remove, _reorder = _resolved(
        "steps", "Steps", steps,
        list_cmds("steps", label="step", add_args=(_text(),), element_blocks=("detail",)))
    assert _arg_names(add) == ("text", "detail", "index", "precedingId")
    detail = add.args[1]
    assert detail.required is False and detail.type == "array"
    assert detail.content == BLOCK_ARRAY
    assert [block.kind for block in detail.block_kinds or ()] == ["paragraph", "code"]
    # Never written raw onto the element - the add converts it into id'd blocks instead.
    assert "detail" not in dict(add.element_map)


def _resolved(section_key, title, field_spec, commands):
    """`commands` as the page type owning `field_spec` resolves them.

    A factory hands back block arguments with no vocabulary; the page type fills them in, so
    that is what every consumer sees and what these tests assert against.
    """
    return PageType(
        tag="xtest-resolved-factory", name="Resolved factory", description="ad-hoc",
        sections=(SectionSpec(section_key, title, (field_spec,)),),
        commands=commands,
        fsm=FSMSpec(name="XTestResolvedFactory", initial="active", states=("active",)),
    ).commands


def test_blocks_cmds_is_three_commands_named_from_the_label():
    """One add per blocks field, named by _setter_label - the section for a `body` field, the
    field key otherwise - beside the remove and reorder it already had."""
    body = _blocks("body", block_kinds=standard_blocks())
    add, remove, reorder = _resolved("body", "Body", body, blocks_cmds("body"))
    assert (add.name, remove.name, reorder.name) == ("addBody", "removeBlock", "reorderBlock")
    assert _arg_names(add) == ("blocks", "index", "precedingId")
    assert _arg_names(remove) == ("blockId",)
    assert _arg_names(reorder) == ("blockId", "toIndex", "precedingId")
    # The add's array carries the field's vocabulary, so the schema and the validator read the
    # same declaration.
    assert add.args[0].content == BLOCK_ARRAY
    assert add.args[0].block_kinds == body.block_kinds
    assert add.args[0].required


def test_blocks_cmds_label_and_name_overrides():
    models = _blocks("models", block_kinds=(_code_block(),))
    add, remove, reorder = _resolved(
        "dataModels", "Data models", models,
        blocks_cmds("dataModels", field="models", label="dataModels",
                    remove_name="removeDataModel", reorder_name="reorderDataModel"))
    assert (add.name, remove.name, reorder.name) == (
        "addDataModels", "removeDataModel", "reorderDataModel")
    # A restricted field offers exactly what it declares.
    assert [block.kind for block in add.args[0].block_kinds or ()] == ["code"]
    named, _remove, _reorder = blocks_cmds("body", add_name="addProse")
    assert named.name == "addProse"


def test_element_blocks_cmds_leads_with_the_element_id():
    """The element noun leads and the declared field key follows, with no pluralizing."""
    steps = _list("items", element_fields=("detail", "status"),
                  element_blocks=(ElementBlocksSpec("detail", (_paragraph_runs(), _code_block())),))
    add, remove, reorder = _resolved(
        "steps", "Steps", steps, element_blocks_cmds("steps", "detail"))
    assert (add.name, remove.name, reorder.name) == (
        "addStepDetail", "removeStepDetail", "reorderStepDetail")
    assert _arg_names(add) == ("stepId", "blocks", "index", "precedingId")
    assert _arg_names(remove) == ("stepId", "blockId")
    assert _arg_names(reorder) == ("stepId", "blockId", "toIndex", "precedingId")
    # element_field is the single seam that routes each command one level deeper.
    for command in (add, remove, reorder):
        assert command.element_field == "detail"
        assert command.section == "steps" and command.field == "items"
    assert [block.kind for block in add.args[1].block_kinds or ()] == ["paragraph", "code"]


def test_validate_block_and_validate_blocks_are_one_grammar():
    """A block legal to create is legal to set, and the reverse - both run validate_block.

    The add and the set are the two paths a block can arrive by; if they ever validated
    separately they could drift, and a block would be settable but not creatable.
    """
    kinds = standard_blocks()
    samples = [
        {"kind": "paragraph", "inlines": ["ok"]},
        {"kind": "heading", "level": 2, "inlines": ["ok"]},
        {"kind": "code", "language": "py", "source": "x = 1"},
        {"kind": "divider"},
    ]
    bad = [
        {"kind": "paragraph", "nope": 1},
        {"kind": "code", "language": "py"},
        {"kind": "not-a-kind"},
        "not-an-object",
    ]
    for entry in samples:
        validate_block(entry, kinds)
        validate_blocks([entry], kinds)
    for entry in bad:
        with pytest.raises(ValidationError) as one:
            validate_block(entry, kinds)
        with pytest.raises(ValidationError) as many:
            validate_blocks([entry], kinds)
        assert str(one.value) == str(many.value)


def test_the_block_surface_is_three_commands_per_field():
    """The headline outcome, and the only place it is pinned.

    One add per blocks field - thirteen page-level fields plus one block-bearing element field - and
    no in-place edit at all: a block is replaced by removing it and adding at its slot.
    """
    adds = [command.name
            for page_type in PRODUCTION_TYPES.values()
            for command in page_type.commands
            if command.kind == ADD_BLOCK]
    assert len(adds) == 14
    document = {command.name for command in PRODUCTION_TYPES["document"].commands}
    assert document == {"addBody", "removeBlock", "reorderBlock", "addLink", "setTitle"}


def test_block_command_names_match_the_declared_surface():
    """Every production add name, and the remove/reorder names it sits beside - which are
    byte-identical to what they were before the sets were dropped."""
    names = {tag: {command.name for command in page_type.commands}
             for tag, page_type in PRODUCTION_TYPES.items()}
    assert {"addBody", "removeBlock", "reorderBlock"} <= names["document"]
    assert {"addDetails", "removeNote", "reorderNote"} <= names["architecture"]
    assert {"addDecision", "removeDecisionBlock", "reorderDecisionBlock",
            "addConsequences", "removeConsequence",
            "reorderConsequence"} <= names["decision-record"]
    assert {"addDesign", "removeDesignBlock", "reorderDesignBlock",
            "addDecisions", "removeDecision", "reorderDecision"} <= names["feature-spec"]
    assert {"addDataModels", "removeDataModel", "reorderDataModel",
            "addStepDetail", "removeStepDetail",
            "reorderStepDetail"} <= names["implementation-plan"]
    # Names stay unique within a type.
    for tag, page_type in PRODUCTION_TYPES.items():
        declared = [command.name for command in page_type.commands]
        assert len(declared) == len(set(declared)), f"{tag} declares a duplicate command name"


def test_two_do_eligible_setters_for_one_field_are_rejected():
    """A `do` field edge names one command, so a second would be silently dropped rather than
    raise. This is what makes the singular key safe against a future page type."""
    body = _blocks("body", block_kinds=standard_blocks())
    two_setters = PageType(
        tag="xtest-two-setters", name="Two setters", description="ad-hoc",
        sections=(SectionSpec("body", "Body", (body,)),),
        commands=(set_prose_cmd("body"), *blocks_cmds("body")),
        fsm=FSMSpec(name="XTestTwoSetters", initial="active", states=("active",)),
    )
    assert any("two field setters" in error
               for error in validate_pagetype_field_setters(two_setters))
    # Every registered type passes it - the five collapsing blocks fields were the only ones
    # that ever carried more than one.
    for page_type in ALL_TYPES.values():
        assert validate_pagetype_field_setters(page_type) == []


def test_a_block_argument_is_resolved_from_its_field():
    """A command factory names the section and field it builds for; the page type is the first
    thing holding both, so it is what turns that into a vocabulary."""
    body = _blocks("body", block_kinds=(_code_block(), _paragraph_runs()))
    page_type = PageType(
        tag="xtest-resolved", name="Resolved", description="ad-hoc",
        sections=(SectionSpec("body", "Body", (body,)),),
        commands=(
            AddBlockCommand(name="addBody", description="add blocks to the body",
                            section="body", field="body",
                            args=(_array("blocks", content=BLOCK_ARRAY), _text("precedingId"))),
            RemoveBlockCommand(name="removeBlock", description="remove a block",
                               section="body", field="body", args=(_text("blockId"),)),
        ),
        fsm=FSMSpec(name="XTestResolved", initial="active", states=("active",)))
    add, remove = page_type.commands
    assert add.args[0].block_kinds == body.block_kinds
    assert [block.kind for block in add.args[0].block_kinds or ()] == ["code", "paragraph"]
    # An argument that carries no blocks is returned untouched, on either command.
    assert add.args[1].block_kinds is None and remove.args[0].block_kinds is None


def _targeted_vocabulary(page_type, command, arg):
    """The vocabulary `arg` should carry, worked out from the sections independently of the
    resolution step - so the two can be compared rather than one trusting the other."""
    field_spec = get_pagetype_field(page_type, command.section, command.field)
    assert field_spec is not None
    element_field = (command.element_field if isinstance(command, BlockCommand)
                     else arg.name if isinstance(command, AddElementCommand) else None)
    if element_field is None:
        return field_spec.block_kinds
    element_blocks = get_element_blocks(field_spec, element_field)
    assert element_blocks is not None
    return element_blocks.block_kinds


def test_resolution_reproduces_the_declared_vocabularies():
    """Every block-carrying argument in the whole registry carries exactly the vocabulary of the
    field it targets. Run while the factories still supply the kinds, this says the resolver reads
    the right field; run after they stop, it says the resolver is the only supplier."""
    checked = 0
    for page_type in ALL_TYPES.values():
        for command in page_type.commands:
            for arg in command.args:
                if arg.content != BLOCK_ARRAY:
                    continue
                assert arg.block_kinds == _targeted_vocabulary(page_type, command, arg), (
                    f"{page_type.tag}.{command.name} argument '{arg.name}'")
                checked += 1
    assert checked >= 8       # 7 page-level fields, plus the element-scoped add


def test_a_block_argument_that_cannot_be_resolved_is_reported_by_the_validator():
    """The validator is where a bad block declaration is caught.

    Every consumer reads block_kinds as "not a block argument" when it is None, so an
    unresolved argument would accept any block, describe itself as an untyped array and lose
    its cross-page ref check. validate_pagetype_block_args reports each reason the resolver
    could not fill one in.
    """
    def page_type(section_spec, command):
        return PageType(
            tag="xtest-unresolvable", name="Unresolvable", description="ad-hoc",
            sections=(section_spec,), commands=(command,),
            fsm=FSMSpec(name="XTestUnresolvable", initial="active", states=("active",)))

    add = AddBlockCommand(name="addBody", description="add blocks to the body",
                          section="body", field="body",
                          args=(_array("blocks", content=BLOCK_ARRAY),))
    undeclared = page_type(
        SectionSpec("body", "Body", (_blocks("other", block_kinds=standard_blocks()),)), add)
    assert any("not a declared field" in e for e in validate_pagetype_block_args(undeclared))
    non_blocks = page_type(SectionSpec("body", "Body", (_prose("body"),)), add)
    assert any("not a blocks field" in e for e in validate_pagetype_block_args(non_blocks))

    items = _list("items", element_fields=("text", "detail"))
    element_add = AddBlockCommand(name="addItemDetail", description="add blocks to an item's detail",
                                  section="items", field="items", element_field="detail",
                                  args=(_text("itemId"), _array("blocks", content=BLOCK_ARRAY)))
    bad_element = page_type(SectionSpec("items", "Items", (items,)), element_add)
    assert any("block-bearing element field" in e for e in validate_pagetype_block_args(bad_element))

    # A block-carrying command that names no field at all is the fourth reason.
    no_field = AddLinkCommand(name="addLoose", description="add loose blocks",
                              args=(_array("blocks", content=BLOCK_ARRAY),))
    loose = page_type(SectionSpec("body", "Body", (_prose("body"),)), no_field)
    assert any("targets no field" in e for e in validate_pagetype_block_args(loose))


def test_an_unresolvable_block_argument_is_left_unfilled_rather_than_raising():
    """Resolution is best-effort setup: a block argument whose target cannot be resolved
    constructs without raising and keeps block_kinds None (the not-a-block-argument sentinel)."""
    add = AddBlockCommand(name="addBody", description="add blocks to the body",
                          section="body", field="body",
                          args=(_array("blocks", content=BLOCK_ARRAY),))
    built = PageType(
        tag="xtest-unfilled", name="Unfilled", description="ad-hoc",
        sections=(SectionSpec("body", "Body", (_prose("body"),)),), commands=(add,),
        fsm=FSMSpec(name="XTestUnfilled", initial="active", states=("active",)))
    resolved = get_pagetype_command(built, "addBody")
    assert resolved is not None and resolved.args[0].block_kinds is None


def test_element_fsm_sites_names_every_declaring_field():
    # test-child declares two element FSMs, on steps.items and checks.items, in that order.
    child = get_page_type("test-child")
    assert [(section, field) for section, field, _fsm in element_fsm_sites(child)] == [
        ("steps", "items"), ("checks", "items")]


def test_element_fsm_sites_is_empty_for_a_type_with_no_element_fsm():
    # test-blocks has no list field at all, so there is nothing to walk.
    assert element_fsm_sites(get_page_type("test-blocks")) == ()


def test_validate_page_type_is_clean_for_every_registered_type():
    # The extraction must not have made any real type invalid.
    for page_type in ALL_TYPES.values():
        assert validate_page_type(page_type) == []


def test_validate_page_types_aggregates_every_defect_into_one_raise():
    # A single type carrying two independent defects surfaces both, tag-prefixed, in one raise.
    body = _blocks("body", block_kinds=standard_blocks())
    broken = PageType(
        tag="xtest-broken", name="Broken", description="ad-hoc",
        sections=(SectionSpec("body", "Body", (body,)),),
        commands=(set_prose_cmd("body"), *blocks_cmds("body")),
        fsm=FSMSpec(name="XBroken", initial="active", states=("active",),
                    status_guidance=(("nope", "x"),)),
    )
    with pytest.raises(ValueError) as exc:
        validate_page_types({broken.tag: broken})
    message = str(exc.value)
    assert "two field setters" in message
    assert "unknown status" in message
    assert "xtest-broken:" in message


def test_validate_page_types_reports_a_status_machine_that_cannot_be_built():
    # `orphan` is unreachable, so the machine cannot be built. The declaration imports cleanly and
    # the failure arrives through validation, named the way its author wrote it.
    unreachable = PageType(
        tag="xtest-unreachable", name="Unreachable", description="ad-hoc",
        sections=(SectionSpec("body", "Body", (_prose("body"),)),),
        commands=(transition_cmd("finish", "draft → done"),),
        fsm=FSMSpec(name="XUnreachable", initial="draft", states=("draft", "done", "orphan")),
    )
    with pytest.raises(ValueError) as exc:
        validate_page_types({unreachable.tag: unreachable})
    message = str(exc.value)
    assert "xtest-unreachable:" in message
    assert "'orphan'" in message
    assert "state_orphan" not in message


def test_validate_page_types_reports_an_element_machine_that_cannot_be_built():
    # An element FSM with an unreachable state cannot build. The page reports it, naming the
    # element spec and the field it is declared on, in the states its author wrote.
    orphan = ElementFSMSpec(name="XOrphanItem", initial="todo",
                            states=("todo", "done", "orphan"),
                            transitions=(("markDone", "todo", "done", "agent"),))
    carrier = PageType(
        tag="xtest-element-orphan", name="ElementOrphan", description="ad-hoc",
        sections=(SectionSpec("items", "Items", (
            _list("items", element_fields=("text", "status"), element_fsm=orphan,
                  description="items"),)),),
        commands=(),
        fsm=FSMSpec(name="XElementOrphan", initial="active", states=("active",)),
    )
    with pytest.raises(ValueError) as exc:
        validate_page_types({carrier.tag: carrier})
    message = str(exc.value)
    assert "xtest-element-orphan:" in message
    assert "'XOrphanItem'" in message
    assert "items.items" in message
    assert "'orphan'" in message
    assert "state_orphan" not in message


def test_validate_page_types_rejects_stage_guidance_on_a_pinned_childs_initial_status():
    # The parent's createPage creates the child in its initial status and carries only the
    # parent's guidance, and the child never moves into its initial status: guidance there is dead.
    child = replace(CHILD, fsm=replace(CHILD.fsm, status_guidance=(("draft", "never shown"),)))
    with pytest.raises(ValueError) as exc:
        validate_page_types({LIFE.tag: LIFE, child.tag: child})
    message = str(exc.value)
    assert "test-child: stage guidance names initial status 'draft'" in message
    assert ("'test-lifecycle' pins this type, and therefore createPage can never be called to "
            "deliver its guidance") in message


def test_validate_page_types_rejects_a_workspace_slot_on_a_pinned_childs_initial_status():
    slot = WorkspaceGuidanceSpec("childSlot", ("draft",), "a slot on the child", "CHILD SLOT: ")
    child = replace(CHILD, workspace_guidance=(slot,))
    with pytest.raises(ValueError) as exc:
        validate_page_types({LIFE.tag: LIFE, child.tag: child})
    message = str(exc.value)
    assert "test-child: workspace guidance 'childSlot' names initial status 'draft'" in message
    assert ("'test-lifecycle' pins this type, and therefore createPage can never be called to "
            "deliver its guidance") in message


def test_validate_page_types_accepts_guidance_past_a_pinned_childs_initial_status():
    # test-child guides `ready`, which its own markReady moves it into; test-lifecycle guides its
    # initial `draft`, and no type pins test-lifecycle.
    assert status_guidance(CHILD.fsm, "ready") is not None
    assert status_guidance(LIFE.fsm, LIFE.fsm.initial) is not None
    assert validate_page_types({LIFE.tag: LIFE, CHILD.tag: CHILD}) is None
    assert validate_page_types(TEST_REGISTRY) is None


def test_validate_page_types_skips_a_pinned_child_missing_from_the_registry():
    # createPage reports an unknown auto-child; a one-type registry lacks the child by construction.
    assert validate_page_types({LIFE.tag: LIFE}) is None


def test_validate_registry_passes_over_the_production_registry(production_mode):
    # The single entry point the primary flows call returns cleanly for the real registry, which is
    # in place only outside test mode.
    from src.pagetypes._registry import validate_registry
    assert validate_registry() is None


def test_declaration_errors_answers_for_the_types_actually_being_served(invalid_declarations):
    # The serving gates cannot use `validate_registry`: it raises, and it names REGISTRY, which is
    # the half a failed reload leaves behind. `declaration_errors` asks the same question of the
    # types in play and hands back the message instead of raising, so a gate can refuse a request.
    from src.pagetypes._registry import declaration_errors
    errors = declaration_errors()
    assert errors is not None
    assert invalid_declarations in errors


def test_declaration_errors_is_none_for_the_production_registry(production_mode):
    # No false quarantine: the real registry validates, so the gates stay out of the way.
    from src.pagetypes._registry import declaration_errors
    assert declaration_errors() is None


def test_production_types_are_exactly_the_registered_ones(production_mode):
    # PRODUCTION_TYPES is written out by hand so the invariants above survive test mode emptying
    # REGISTRY; this is what fails when a page type is added or removed and the list is not.
    from src.pagetypes._registry import registered_pagetypes
    assert registered_pagetypes() == PRODUCTION_TYPES


def test_every_production_authoring_command_is_legal_in_some_status(production_mode):
    # A terminal status locks authoring unless the command names it in legal_in, so a type whose
    # only status is terminal must opt its commands back in or become read-only.
    for page_type in PRODUCTION_TYPES.values():
        page = create_page(page_type, "x", None, lambda prefix: f"{prefix}:1")
        legal: set[str] = set()
        for status in page_type.fsm.states:
            in_status = replace(page, status=status)
            legal |= {name for name, ok in legal_commands(in_status, page_type, ignore_requirements=True).items()
                      if ok}
        authoring = {command.name for command in page_type.commands
                     if not isinstance(command, StatusTransitionCommand)}
        assert authoring <= legal, (page_type.tag, authoring - legal)


# --- one dataclass per command kind ------------------------------------------
def test_factories_build_the_class_of_their_kind():
    add, remove, reorder = list_cmds("items")
    assert type(add) is AddElementCommand and add.kind == ADD_ELEMENT
    assert type(remove) is RemoveElementCommand and type(reorder) is ReorderElementCommand
    assert type(set_prose_cmd("summary")) is SetProseCommand
    assert type(set_scalar_cmd("kind", "value")) is SetScalarCommand
    block_add, block_remove, block_reorder = blocks_cmds("body")
    assert (type(block_add), type(block_remove), type(block_reorder)) == (
        AddBlockCommand, RemoveBlockCommand, ReorderBlockCommand)
    assert block_add.element_field is None
    assert type(transition_cmd("go", "a -> b")) is TransitionCommand
    assert type(add_link_cmd()) is AddLinkCommand and type(set_title_cmd()) is SetTitleCommand


def test_compound_holds_its_add_as_a_step():
    compound = transition_on_add_cmd("close", "open -> closed", section="resolution",
                                     field="commits", add_args=(_text("sha"),))
    assert type(compound) is CompoundCommand and compound.kind == COMPOUND
    assert (compound.event, compound.dest, compound.legal_in) == ("close", "closed", ("open",))
    (add,) = compound.steps
    assert type(add) is AddElementCommand
    assert (add.section, add.field) == ("resolution", "commits")
    assert add.args == compound.args and add.element_map == (("sha", "sha"),)


def test_compound_rejects_a_status_transition_step():
    with pytest.raises(ValueError, match="status transition"):
        CompoundCommand(name="close", event="close", dest="closed",
                        steps=(transition_cmd("go", "a -> b"),))  # type: ignore[arg-type]


def test_is_field_setter_by_class():
    page_add, *_ = blocks_cmds("body")
    element_add, *_ = element_blocks_cmds("steps", "detail")
    assert is_field_setter(page_add) and not is_field_setter(element_add)
    assert is_field_setter(set_prose_cmd("summary"))
    assert not is_field_setter(transition_cmd("go", "a -> b"))


def test_an_editable_list_gains_an_in_place_edit_over_its_add_args():
    *_, edit = list_cmds("items", add_args=(_text("text"), _text("kind", choices=("a", "b"))),
                         legal_in=("draft",), editable=True)
    assert isinstance(edit, SetElementFieldCommand)
    assert edit.name == "editItem"
    assert edit.description == "edit an item in place"
    assert [(arg.name, arg.required) for arg in edit.args] == [
        ("itemId", True), ("text", False), ("kind", False)]
    assert edit.args[2].choices == ("a", "b")               # the add's choices survive
    assert edit.element_map == (("text", "text"), ("kind", "kind"))
    assert edit.element_const == ()
    assert edit.legal_in == ("draft",)                      # inherited from the list
    assert not is_field_setter(edit)                         # never a do-list setter


def test_a_list_is_not_editable_unless_asked():
    commands = list_cmds("items", add_args=(_text(),))
    assert not any(isinstance(command, SetElementFieldCommand) for command in commands)


def test_an_editable_list_cannot_carry_a_ref_check():
    with pytest.raises(ValueError, match="ref_check"):
        _ = list_cmds("notes", add_args=(_text("questionId"), _text()), editable=True,
                      ref_check=RefCheck(arg="questionId", scope="parent",
                                         section="questions", field="items"))


def test_a_fixed_prose_field_is_normalized_seeded_and_reseeded():
    notice = _prose("body", fixed="""
        line one
          indented
        """, description="a fixed notice")
    assert notice.fixed == "line one\n  indented"
    page_type = PageType(
        tag="xtest-fixed", name="Fixed", description="ad-hoc",
        sections=(SectionSpec("notice", "Notice", (notice,)),
                  SectionSpec("summary", "Summary", (_prose("body", description="x"),))),
        commands=(set_prose_cmd("summary"),),
        fsm=FSMSpec(name="XTestFixedSeed", initial="active", states=("active",)))
    assert initial_sections(page_type)["notice"]["body"] == "line one\n  indented"
    stale = {"notice": {"body": "old text"}, "summary": {"body": "kept"}}
    assert initial_sections(page_type, stale) == {
        "notice": {"body": "line one\n  indented"}, "summary": {"body": "kept"}}
    assert _prose("body").fixed is None


@pytest.mark.parametrize("kind", [SCALAR, LIST, BLOCKS])
def test_fixed_on_a_non_prose_field_is_reported(kind: str):
    field = FieldSpec(key="f", kind=kind, fixed="x",
                      element_fields=("text",) if kind == LIST else None,
                      block_kinds=_kinds("paragraph") if kind == BLOCKS else ())
    assert "f: fixed is only valid on a prose field." in validate_field_spec(field)


def test_a_web_only_fixed_prose_field_is_declared_through_prose():
    field = _prose("body", fixed="x", web_only=True, description="d")
    assert field.web_only is True and field.fixed == "x"
    assert _prose("body", fixed="x").web_only is False
    assert validate_field_spec(field) == []


def test_web_only_without_fixed_text_is_reported():
    field = FieldSpec(key="f", kind=PROSE, web_only=True)
    assert "f: web_only is only valid on a fixed field." in validate_field_spec(field)


def test_a_command_writing_a_fixed_field_is_reported():
    page_type = PageType(
        tag="xtest-fixed-written", name="Fixed", description="ad-hoc",
        sections=(SectionSpec("notice", "Notice", (_prose("body", fixed="x", description="d"),)),),
        commands=(set_prose_cmd("notice"),),
        fsm=FSMSpec(name="XTestFixedWritten", initial="active", states=("active",)))
    assert validate_pagetype_fixed_fields(page_type) == [
        "notice.body is fixed - command 'setNotice' may not write it."]
    assert "xtest-fixed-written: notice.body is fixed - command 'setNotice' may not write it." in (
        validate_page_type(page_type))


def test_a_transition_declares_holds_beside_its_parent_guards():
    hold = ParentHold("test-lifecycle", ("planning",), "the parent must be planning")
    command = transition_cmd("markReady", "draft -> ready", holds=(hold,))
    assert command.holds == (hold,) and command.parent_guards == ()
    assert transition_cmd("reopen", "ready -> draft").holds == ()
    compound = transition_on_add_cmd("close", "open -> closed", section="s", field="f",
                                     add_args=(), holds=(hold,))
    assert compound.holds == (hold,)


def test_the_guards_that_keep_a_stage_closed_are_holds():
    def declaring(attribute):
        return {(tag, command.name) for tag, page_type in PRODUCTION_TYPES.items()
                for command in page_type.commands
                if isinstance(command, StatusTransitionCommand) and getattr(command, attribute)}
    assert declaring("holds") == {
        ("feature-spec", "markSealed"), ("implementation-plan", "markReady"),
        ("testing-plan", "markReady"), ("agent-plan", "markReady"),
        ("solution-investigation", "begin"), ("speckit-tasks", "openTasks")}
    assert declaring("parent_guards") == {
        ("speckit-tasks", "reviseTasks"), ("speckit-tasks", "closeTasks"),
        ("speckit-tasks", "reopenTasks"), ("solution-investigation", "reopen")}


def test_optional_setters_are_first_offered_in_the_stage_their_field_belongs_to():
    def first(page_type, name):
        return first_allowed_status(page_type, get_pagetype_command(page_type, name))
    assert first(_FEATURE_BRIEF, "setPullRequestUrl") == "done"
    assert first(_BUG_REPORT, "setPullRequestUrl") == "done"
    assert first(_SIMPLE_CHANGE, "setPullRequestUrl") == "done"
    assert first(_SPECKIT_SPEC, "setPullRequestUrl") == "implement"
    assert first(_EPIC, "addContract") == "decomposition"
    assert first(_EPIC, "setScheduling") == "decomposition"
    assert first(_SPECKIT_SPEC, "askQuestion") == "specify"
    assert first(_SPECKIT_BUG, "askQuestion") == "assess"
    assert first(_SOLUTION_INVESTIGATION, "addQuestion") == "investigating"
    # Answering keeps its own legality, so a question can still be answered in any status.
    assert get_pagetype_command(_SPECKIT_SPEC, "answerQuestion").legal_in is None


def test_plan_marks_are_legal_only_in_ready():
    for page_type, names in ((_IMPLEMENTATION_PLAN, ("markStepDone", "markStepSkipped", "markStepTodo")),
                             (_TESTING_PLAN, ("markCasePassed", "markCaseFailed", "markCaseSkipped"))):
        for name in names:
            assert get_pagetype_command(page_type, name).legal_in == ("ready",)
