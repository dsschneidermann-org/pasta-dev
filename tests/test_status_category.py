"""Unit tests for the status categories the web UI derives from a page type's FSM (src.status_category)."""

from types import MappingProxyType

from src.pagetypes._registry import get_page_type
from src.pagetypes.core.specs import FSMSpec
from src.status_category import (CATEGORY_LABELS, CATEGORY_ORDER, ENDED, IN_PROGRESS, TODO,
                                 category_of, has_lifecycle, status_categories)


def _fsm(initial, states, *edges):
    return FSMSpec(name="x", initial=initial, states=tuple(states),
                   transitions=tuple((f"{source}-{dest}", source, dest, "agent") for source, dest in edges))


def test_an_initial_status_with_no_way_out_is_ended():
    assert status_categories(_fsm("a", ["a"])) == {"a": ENDED}


def test_an_initial_status_with_a_way_out_is_to_do():
    assert status_categories(_fsm("a", ["a", "b"], ("a", "b")))["a"] == TODO


def test_a_status_with_no_outgoing_transition_is_ended():
    assert status_categories(_fsm("a", ["a", "b"], ("a", "b")))["b"] == ENDED


def test_a_self_loop_does_not_count_as_a_way_out():
    assert status_categories(_fsm("a", ["a", "b"], ("a", "b"), ("b", "b")))["b"] == ENDED


def test_a_status_that_only_loops_back_to_an_earlier_status_is_ended():
    # A closed bug can be reopened, and open comes before closed, so closed has ended.
    fsm = _fsm("draft", ["draft", "open", "closed"],
               ("draft", "open"), ("open", "closed"), ("closed", "open"))
    assert status_categories(fsm) == {"draft": TODO, "open": IN_PROGRESS, "closed": ENDED}


def test_a_status_with_any_way_forward_is_in_progress():
    # done can go back to building or on to shipped, so it has not ended yet.
    fsm = _fsm("draft", ["draft", "building", "done", "shipped"],
               ("draft", "building"), ("building", "done"), ("done", "building"), ("done", "shipped"))
    assert status_categories(fsm)["done"] == IN_PROGRESS
    assert status_categories(fsm)["shipped"] == ENDED


def test_a_target_only_reachable_through_the_status_itself_is_not_before_it():
    # c reaches b again, but the initial status only reaches c through b.
    fsm = _fsm("a", ["a", "b", "c"], ("a", "b"), ("b", "c"), ("c", "b"))
    assert status_categories(fsm) == {"a": TODO, "b": IN_PROGRESS, "c": ENDED}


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
                   "blocked": ENDED, "accepted": ENDED},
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


def test_the_production_registry_derives_as_the_brief_mapped_it(production_mode):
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
