"""Unit tests for the status categories the web UI reads off a page type's FSM (src.status_category)."""

from types import MappingProxyType

from src.pagetypes._registry import get_page_type
from src.pagetypes.core.specs import FSMSpec
from src.status_category import (CATEGORY_LABELS, CATEGORY_ORDER, ENDED, IN_PROGRESS, TODO,
                                 category_of, has_lifecycle, status_categories)


def _fsm(initial, states, *edges, terminal=()):
    return FSMSpec(name="x", initial=initial, states=tuple(states), terminal_states=tuple(terminal),
                   transitions=tuple((f"{source}-{dest}", source, dest, "agent") for source, dest in edges))


def test_a_declared_terminal_status_is_ended_even_with_a_way_out():
    # A closed bug can be reopened; it is Ended because the type says it is finished.
    fsm = _fsm("draft", ["draft", "open", "closed"], ("draft", "open"), ("open", "closed"), ("closed", "open"),
               terminal=["closed"])
    assert status_categories(fsm) == {"draft": TODO, "open": IN_PROGRESS, "closed": ENDED}


def test_a_status_is_never_ended_by_its_shape_alone():
    # No way out, and a way out that only leads back, are both In progress until declared.
    assert status_categories(_fsm("a", ["a", "b"], ("a", "b")))["b"] == IN_PROGRESS
    fsm = _fsm("draft", ["draft", "open", "closed"], ("draft", "open"), ("open", "closed"), ("closed", "open"))
    assert status_categories(fsm)["closed"] == IN_PROGRESS


def test_the_initial_status_is_to_do_unless_declared_terminal():
    assert status_categories(_fsm("a", ["a"])) == {"a": TODO}
    assert status_categories(_fsm("a", ["a"], terminal=["a"])) == {"a": ENDED}


def test_the_categories_are_read_only():
    assert isinstance(status_categories(_fsm("a", ["a"])), MappingProxyType)


TEST_TYPES = {
    "test-fields": {"active": ENDED},
    "test-blocks": {"active": ENDED},
    "test-child": {"draft": TODO, "ready": ENDED},
    "test-element-blocks": {"draft": TODO, "ready": ENDED},
    "test-flow": {"draft": TODO, "open": IN_PROGRESS, "closed": ENDED},
    "test-lifecycle": {"draft": TODO, "planning": IN_PROGRESS, "building": IN_PROGRESS,
                       "review": IN_PROGRESS, "done": ENDED, "abandoned": ENDED},
}


def test_the_test_registry_derives_as_the_spec_lists():
    assert {tag: dict(status_categories(get_page_type(tag).fsm)) for tag in TEST_TYPES} == TEST_TYPES


PRODUCTION_TYPES = {
    "agent-plan": {"draft": TODO, "ready": IN_PROGRESS, "working": IN_PROGRESS, "finished": IN_PROGRESS,
                   "blocked": IN_PROGRESS, "accepted": ENDED},
    "architecture": {"authoring": TODO, "current": ENDED},
    "bug-report": {"draft": TODO, "open": IN_PROGRESS, "review": IN_PROGRESS, "done": IN_PROGRESS, "closed": ENDED},
    "decision-record": {"authoring": TODO, "accepted": ENDED},
    "document": {"active": ENDED},
    "epic": {"draft": TODO, "grounding": IN_PROGRESS, "decomposition": IN_PROGRESS, "planReview": IN_PROGRESS,
             "executing": IN_PROGRESS, "review": IN_PROGRESS, "shipped": ENDED, "abandoned": ENDED},
    "feature-brief": {"draft": TODO, "grounding": IN_PROGRESS, "spec": IN_PROGRESS, "planning": IN_PROGRESS,
                      "planReview": IN_PROGRESS, "building": IN_PROGRESS, "review": IN_PROGRESS,
                      "done": IN_PROGRESS, "shipped": ENDED, "abandoned": ENDED},
    "feature-spec": {"draft": TODO, "sealed": ENDED},
    "implementation-plan": {"draft": TODO, "ready": ENDED},
    "simple-change": {"draft": TODO, "open": IN_PROGRESS, "review": IN_PROGRESS, "done": IN_PROGRESS,
                      "closed": ENDED},
    "solution-investigation": {"waiting": TODO, "investigating": IN_PROGRESS, "reported": ENDED,
                               "ruledOut": ENDED},
    "spike": {"draft": TODO, "researching": IN_PROGRESS, "deciding": IN_PROGRESS, "briefing": IN_PROGRESS,
              "handedOff": ENDED, "abandoned": ENDED},
    "testing-plan": {"draft": TODO, "ready": ENDED},
    "toc": {"active": ENDED},
}


def test_the_production_registry_categorises_as_declared(production_mode):
    assert ({tag: dict(status_categories(get_page_type(tag).fsm)) for tag in PRODUCTION_TYPES}
            == PRODUCTION_TYPES)


def test_an_unregistered_type_or_undeclared_status_is_in_progress():
    assert category_of(None, "anything") == IN_PROGRESS
    assert category_of(get_page_type("test-flow"), "no-such-status") == IN_PROGRESS
    assert category_of(get_page_type("test-flow"), "closed") == ENDED


def test_a_type_has_a_lifecycle_when_any_status_is_in_progress():
    assert has_lifecycle(get_page_type("test-flow")) is True
    assert has_lifecycle(get_page_type("test-fields")) is False
    assert has_lifecycle(get_page_type("test-child")) is False
    assert has_lifecycle(None) is True


def test_reference_types_have_no_lifecycle(production_mode):
    assert [tag for tag in sorted(PRODUCTION_TYPES) if not has_lifecycle(get_page_type(tag))] == [
        "architecture", "decision-record", "document", "feature-spec", "implementation-plan",
        "testing-plan", "toc"]


def test_groups_run_to_do_in_progress_ended():
    assert CATEGORY_ORDER == (TODO, IN_PROGRESS, ENDED)
    assert [CATEGORY_LABELS[category] for category in CATEGORY_ORDER] == ["To do", "In progress", "Ended"]
