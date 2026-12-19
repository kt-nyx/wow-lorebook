"""Bounded original reads near the soft target, with no new decision allowance."""

from copy import deepcopy
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from pipeline.research.context_window import (
    ReadRestriction,
    ReadWindow,
    lead_result_present,
    original_result_present,
)
from pipeline.research.wire import compact_source_records


def tool(name: str, properties: dict[str, Any] | None = None) -> dict[str, Any]:
    properties = properties or {}
    return {"type": "function", "name": name, "strict": True, "parameters": {
        "type": "object", "properties": properties, "required": list(properties), "additionalProperties": False,
    }}


def schemas() -> list[dict[str, Any]]:
    bounds = {"start": {"type": "integer", "minimum": 0},
              "max_chars": {"type": "integer", "minimum": 1, "maximum": 6000}}
    return [
        tool("search_sources"), tool("wiki_search"), tool("list_source_links"),
        tool("source_fields"), tool("quest_structure"), tool("version_signals"),
        tool("find_in_source"), tool("register_targets"),
        tool("read_source", {"document_id": {"type": "string"},
                             "selection": {"type": ["string", "null"]}, **bounds}),
        tool("read_context", {"handle": {"type": "string"}, **bounds}),
        tool("reread_evidence", {"evidence_id": {"type": "string"}}),
        tool("capture_wiki_page", {"candidate_handle": {"type": "string"}}),
    ]


def read_args(**changes: Any) -> dict[str, Any]:
    return {"document_id": "doc-source", "selection": "History", "start": 0, "max_chars": 6000, **changes}


def original() -> dict[str, Any]:
    return {"units": [{"document_id": "doc-source", "evidence_id": "ev-original",
                       "text": "The source's original explanation.", "context_handles": ["ctx-note"]}]}


def observe(window: ReadWindow, name: str, args: dict[str, Any], result: dict[str, Any], **changes: Any) -> ReadWindow:
    settings = {"offered": True, "oversized": False, "above_soft": True, "turns_remaining": 2, **changes}
    return window.observe(name, args, result, **settings)


def test_normal_reading_below_soft_does_not_consume_the_later_completion_window() -> None:
    window, available = ReadWindow().tools(schemas(), tool("submit"), above_soft=False, turns_remaining=4)
    assert [item["name"] for item in available] == [item["name"] for item in schemas()] + ["submit"]
    window = observe(window, "read_source", read_args(), original(), above_soft=False)
    assert window.mode == "normal" and not window.retry_used
    window, available = window.tools(schemas(), tool("submit"), above_soft=True, turns_remaining=2)
    assert window.mode == "await_original"
    assert {item["name"] for item in available} == {
        "read_source", "read_context", "reread_evidence", "capture_wiki_page", "submit",
    }


@pytest.mark.parametrize("name,result", [
    ("search_sources", {"results": [{"document_id": "doc-next", "snippet": "A lead"}]}),
    ("wiki_search", {"results": [{"candidate_handle": "candidate-next"}]}),
    ("list_source_links", {"links": [{"candidate_handle": "candidate-next"}]}),
    ("source_fields", {"items": [{"id": "infobox:Type"}]}),
    ("quest_structure", {"items": [{"id": "quest:Start"}]}),
    ("find_in_source", {"matches": [{"selection": "block:9", "snippet": "Read it"}]}),
    ("version_signals", {"items": [{"kind": "version_marker", "value": "An era"}]}),
    ("version_signals", {"context_handles": ["ctx-version"]}),
])
def test_a_lead_crossing_soft_retains_one_original_read_then_submission(name: str, result: dict[str, Any]) -> None:
    assert lead_result_present(name, result)
    assert not original_result_present(result)
    window = observe(ReadWindow(), name, {}, result)
    assert window.mode == "await_original"
    with pytest.raises(ValueError, match="original-source"):
        window.validate_call("search_sources", {})
    window.validate_call("read_source", read_args())
    window = observe(window, "read_source", read_args(), original(), turns_remaining=1)
    assert window.mode == "must_submit"
    _, available = window.tools(schemas(), tool("submit"), above_soft=False, turns_remaining=1)
    assert [item["name"] for item in available] == ["submit"]


def test_above_soft_initial_packet_gets_a_direct_read_but_no_extra_decisions() -> None:
    window, available = ReadWindow().tools(schemas(), tool("submit"), above_soft=True, turns_remaining=2)
    assert window.mode == "await_original" and "read_source" in {item["name"] for item in available}
    window = observe(window, "read_source", read_args(), original(), turns_remaining=1)
    assert window.mode == "must_submit"
    window, available = ReadWindow().tools(schemas(), tool("submit"), above_soft=True, turns_remaining=1)
    assert window.mode == "must_submit" and [item["name"] for item in available] == ["submit"]
    with pytest.raises(ValueError, match="No allocated"):
        window.tools(schemas(), tool("submit"), above_soft=True, turns_remaining=0)


@pytest.mark.parametrize("result", [{"units": []}, {"status": "unavailable"},
                                   {"status": "invalid_request", "units": original()["units"]}])
def test_empty_or_unavailable_original_ends_window_without_establishing_support(result: dict[str, Any]) -> None:
    assert not original_result_present(result)
    window = observe(ReadWindow("await_original"), "read_source", read_args(), result)
    assert window.mode == "must_submit"


def test_one_smaller_read_retry_is_bound_to_the_same_original_and_terminal_capacity() -> None:
    restriction = ReadRestriction.from_read("read_source", read_args(), max_chars=3000)
    window = observe(ReadWindow("await_original"), "read_source", read_args(),
                     {"status": "source_result_too_large"}, offered=False, oversized=True, smaller_retry=restriction)
    assert window.mode == "retry_smaller" and window.retry_used
    _, available = window.tools(schemas(), tool("submit"), above_soft=False, turns_remaining=2)
    assert [item["name"] for item in available] == ["read_source", "submit"]
    schema = available[0]["parameters"]
    valid = read_args(max_chars=2000)
    Draft202012Validator(schema).validate(valid)
    window.validate_call("read_source", valid)
    for args in [read_args(document_id="doc-foreign", max_chars=2000), read_args(start=1, max_chars=2000),
                 read_args(selection="Another account", max_chars=2000), read_args(max_chars=6000)]:
        assert list(Draft202012Validator(schema).iter_errors(args))
        with pytest.raises(ValueError, match="Smaller retry"):
            window.validate_call("read_source", args)
    with pytest.raises(ValueError):
        window.validate_call("capture_wiki_page", {"candidate_handle": "another-article"})
    final = observe(window, "read_source", valid, original(), turns_remaining=1)
    assert final.mode == "must_submit" and final.retry_used
    exhausted = observe(window, "read_source", valid, {}, offered=False, oversized=True,
                        smaller_retry=ReadRestriction.from_read("read_source", valid, max_chars=1000))
    assert exhausted.mode == "must_submit" and exhausted.retry_used


def test_smaller_retry_cannot_use_the_last_allocated_submission_decision() -> None:
    restriction = ReadRestriction.from_read("read_source", read_args(), max_chars=3000)
    window = observe(ReadWindow("await_original"), "read_source", read_args(), {},
                     offered=False, oversized=True, turns_remaining=1, smaller_retry=restriction)
    assert window.mode == "must_submit" and not window.retry_used


def test_oversized_capture_uses_its_admitted_document_lead_without_capturing_again() -> None:
    envelope = {"status": "source_result_too_large", "document_id": "doc-new-capture"}
    restriction = ReadRestriction("read_source", "doc-new-capture", 0, 3000, 6000)
    assert not original_result_present(envelope)
    window = observe(ReadWindow("await_original"), "capture_wiki_page", {"candidate_handle": "candidate"},
                     envelope, offered=False, oversized=True, smaller_retry=restriction)
    window, available = window.tools(schemas(), tool("submit"), above_soft=True, turns_remaining=2)
    assert [item["name"] for item in available] == ["read_source", "submit"]
    window.validate_call("read_source", read_args(document_id="doc-new-capture", selection=None, max_chars=3000))
    assert "capture_wiki_page" not in str(available)


def test_exact_reread_retry_requires_host_original_coordinates() -> None:
    with pytest.raises(ValueError, match="host-resolved"):
        ReadRestriction.from_read("reread_evidence", {"evidence_id": "ev-read"}, max_chars=100)
    restriction = ReadRestriction("read_context", "ctx-original", 12, 100, 400)
    window = observe(ReadWindow("await_original"), "reread_evidence", {"evidence_id": "ev-read"}, {},
                     offered=False, oversized=True, smaller_retry=restriction)
    window.validate_call("read_context", {"handle": "ctx-original", "start": 12, "max_chars": 100})
    with pytest.raises(ValueError, match="Smaller retry"):
        window.validate_call("read_context", {"handle": "ctx-other", "start": 12, "max_chars": 100})


def test_explicit_host_smaller_selection_can_narrow_but_not_switch_the_document() -> None:
    restriction = ReadRestriction("read_source", "doc-source", 0, 3000, 6000,
                                  selection="block:4", allow_selection_change=True)
    window = observe(ReadWindow(), "read_source", read_args(), {}, offered=False, oversized=True,
                     smaller_retry=restriction)
    window.validate_call("read_source", read_args(selection="block:4", max_chars=1000))
    with pytest.raises(ValueError, match="changes the original"):
        observe(ReadWindow(), "read_source", read_args(), {}, offered=False, oversized=True,
                smaller_retry=ReadRestriction("read_source", "doc-foreign", 0, 3000, 6000, selection="History"))


def test_exact_delivered_result_replay_rebuilds_same_window_and_consumed_retry() -> None:
    restriction = ReadRestriction.from_read("read_source", read_args(), max_chars=3000)
    events = [
        ("search_sources", {}, {"results": [{"document_id": "doc-source"}]}, {}),
        ("read_source", read_args(), {"status": "source_result_too_large"},
         {"offered": False, "oversized": True, "smaller_retry": restriction}),
        ("read_source", read_args(max_chars=3000), original(), {"turns_remaining": 1}),
    ]
    def replay() -> list[ReadWindow]:
        states = [ReadWindow()]
        for name, arguments, delivery, flags in events:
            states.append(observe(states[-1], name, arguments, delivery, **flags))
        return states
    assert replay() == replay()
    assert [state.mode for state in replay()] == ["normal", "await_original", "retry_smaller", "must_submit"]
    assert replay()[-1].retry_used


def test_compact_originals_are_detected_but_snippets_and_hidden_error_payloads_are_not() -> None:
    result = original()
    result["units"] = compact_source_records(result["units"])
    assert original_result_present(result)
    assert not original_result_present({"results": [{"evidence_id": "ev-forged", "text": "A search snippet"}]})
    assert not original_result_present({"status": "source_result_too_large", "units": result["units"]})


def test_tool_selection_owns_its_values_and_host_can_force_terminal_when_hard_admission_fails() -> None:
    source_schemas, terminal = schemas(), tool("submit")
    before = deepcopy(source_schemas)
    window, selected = ReadWindow().tools(source_schemas, terminal, above_soft=True, turns_remaining=3)
    selected[0]["name"] = "changed"
    assert source_schemas == before and terminal == tool("submit")
    window, selected = window.force_submit().tools(source_schemas, terminal, above_soft=True, turns_remaining=3)
    assert window.mode == "must_submit" and selected == [terminal]


@pytest.mark.parametrize("values", [
    {"max_chars": 6000}, {"max_chars": 0}, {"start": -1}, {"tool_name": "read_context", "selection": "History"},
])
def test_retry_rejects_unchanged_or_invalid_bounds(values: dict[str, Any]) -> None:
    args = {"tool_name": "read_source", "target": "doc-source", "start": 0,
            "max_chars": 3000, "original_max_chars": 6000, **values}
    with pytest.raises(ValueError, match="smaller"):
        ReadRestriction(**args)
