"""Delivery grants source passages, not a nested reference or a model echo."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from pipeline.research.guide_delivery import (
    history_original_records,
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    phase_original_ids,
    validate_original_records,
)
from pipeline.research.wire import compact_source_records


def record(key="ev-one", text="Original passage."):
    return {"evidence_id": key, "document_id": "doc-one", "text": text,
            "start": 0, "end": len(text), "kind": "paragraph"}


@pytest.mark.parametrize("container", ["source_records", "units", "registry_evidence", "orientation"])
@pytest.mark.parametrize("compact", [False, True])
def test_declared_containers_preserve_exact_originals(container, compact):
    row = record()
    value = compact_source_records([row]) if compact else [row]
    packet = {container: {"units": value} if container == "orientation" else value}
    assert packet_original_records(packet) == {row["evidence_id"]: row}


def test_metadata_and_nested_echoes_do_not_grant_delivery_or_lose_read_handles():
    packet = {"candidate_inventory": {"evidence_id": "ev-only-reference"},
              "omitted_evidence_ids": ["ev-omitted"], "document_id": "readable-doc",
              "metadata": {"source_records": [record()]}}
    before = deepcopy(packet)
    assert packet_original_records(packet) == {}
    assert packet == before


def test_history_excludes_model_actions_and_opaque_outputs():
    row = record()
    history = [{"type": "function_call", "arguments": {"source_records": [record("ev-model")]}},
               {"role": "assistant", "content": {"source_records": [record("ev-prose")]}},
               {"role": "user", "content": {"source_records": [row]}},
               {"type": "function_call_output", "output": {"units": [record("ev-tool")]}}]
    assert set(history_original_records(history)) == {"ev-one", "ev-tool"}


def test_duplicate_originals_match_all_scope_and_extension_fields():
    row = {**record(), "context_spans": [{"phase": "original"}]}
    assert packet_original_records({"source_records": [row], "units": [row]}) == {"ev-one": row}
    changed = {**row, "context_spans": [{"phase": "different"}]}
    with pytest.raises(ValueError, match="Conflicting delivered original"):
        packet_original_records({"source_records": [row], "units": [changed]})


def test_bare_reference_in_source_container_is_not_a_record():
    with pytest.raises(ValueError, match="reference without its original"):
        packet_original_records({"source_records": [{"evidence_id": "ev-metadata"}]})


def test_empty_original_field_and_exact_consumer_validation():
    row = record(text="")
    originals = packet_original_records({"units": [row]})
    validate_original_records(SimpleNamespace(record=lambda _: row), originals)
    assert original_delivery_receipt(originals)["evidence_ids"] == ["ev-one"]
    with pytest.raises(ValueError, match="differs from its source reader"):
        validate_original_records(SimpleNamespace(record=lambda _: {**row, "start": 2}), originals)


def test_historical_phase_reconstructs_literals_never_offered_or_cache():
    phase = SimpleNamespace(offered={"ev-metadata"}, history=[
        {"role": "user", "content": {"source_records": [record()]}}])
    assert phase_original_ids(phase) == {"ev-one"}
    archived = SimpleNamespace(delivered_history=phase.history, offered={"ev-metadata"})
    assert phase_original_ids(archived) == {"ev-one"}
    with pytest.raises(AttributeError):
        phase_original_ids(SimpleNamespace(offered={"ev-metadata"}))


def test_receipt_is_order_independent_and_binds_actual_record_values():
    first, second = record(), record("ev-two")
    receipt = original_delivery_receipt({"ev-one": first, "ev-two": second})
    assert receipt == original_delivery_receipt({"ev-two": second, "ev-one": first})
    assert receipt != original_delivery_receipt({"ev-one": record(text="Changed."), "ev-two": second})


@pytest.mark.parametrize("rich_first", [False, True])
def test_optional_pointer_projection_retains_only_the_actual_delivered_pointer(rich_first):
    sparse = record()
    rich = {**sparse, "pointer": {"source_id": "one", "locator": "block:0:0:17",
                                 "revision_id": "revision-one", "excerpt_hash": "hash-one"}}
    first, second = (rich, sparse) if rich_first else (sparse, rich)
    before = deepcopy((first, second))
    merged = merge_original_records({"ev-one": first}, {"ev-one": second})
    assert merged == {"ev-one": rich}
    assert packet_original_records({"units": [first, second]}) == merged
    assert history_original_records([{"role": "user", "content": {"units": [first]}},
                                    {"type": "function_call_output", "output": {"units": [second]}}]) == merged
    validate_original_records(SimpleNamespace(record=lambda _: rich), merged)
    assert original_delivery_receipt({"ev-one": sparse}) != original_delivery_receipt(merged)
    assert (first, second) == before
    with pytest.raises(ValueError, match="differs from its source reader"):
        validate_original_records(SimpleNamespace(record=lambda _: {**rich, "pointer": {}}), merged)


@pytest.mark.parametrize("change", ["pointer", "text", "context", "null", "invalid"])
def test_optional_pointer_projection_does_not_merge_conflicting_or_placeholder_records(change):
    sparse = record()
    rich = {**sparse, "pointer": {"source_id": "one", "locator": "block:0:0:17",
                                 "revision_id": "revision-one", "excerpt_hash": "hash-one"}}
    other = deepcopy(sparse)
    if change == "pointer":
        other = {**rich, "pointer": {**rich["pointer"], "revision_id": "other"}}
    elif change == "text":
        other["text"] = "Changed original."
    elif change == "context":
        other["context_spans"] = [{"phase": "later"}]
    else:
        rich["pointer"] = None if change == "null" else {}
    for left, right in ((rich, other), (other, rich)):
        with pytest.raises(ValueError):
            merge_original_records({"ev-one": left}, {"ev-one": right})


def test_history_owns_one_copy_per_unique_original_without_recopying_cumulative_history(monkeypatch):
    from pipeline.research import guide_delivery

    first = {**record(), "context_spans": [{"phase": "original"}]}
    second = record("ev-two")
    history = [{"role": "user", "content": {"source_records": [first, second]}}]
    for _ in range(20):
        history.extend([{"type": "function_call_output", "output": {"units": [first]}},
                        {"type": "function_call_output", "output": {"metadata": "no originals"}}])
    copies = []
    original = guide_delivery.deepcopy

    def counted(value):
        copies.append(value["evidence_id"])
        return original(value)

    monkeypatch.setattr(guide_delivery, "deepcopy", counted)
    result = history_original_records(history)
    assert copies == ["ev-one", "ev-two"]
    first["context_spans"][0]["phase"] = "changed input"
    assert result["ev-one"]["context_spans"] == [{"phase": "original"}]
    result["ev-two"]["text"] = "changed output"
    assert second["text"] == "Original passage."


def test_incremental_merge_still_validates_address_after_equal_duplicate():
    row = record()
    with pytest.raises(ValueError, match="record address changed"):
        merge_original_records({"ev-one": row}, {"wrong-key": row})


@pytest.mark.parametrize(("first_value", "last_value"), [(1, True), (True, 1), (1, 1.0),
    (1.0, 1), (0, -0.0), (-0.0, 0.0)])
def test_python_equal_json_scope_values_keep_exact_last_representative(first_value, last_value):
    from pipeline.research.runtime import canonical_bytes

    first = {**record(), "scope": {"nested": [{"value": first_value}]}}
    last = {**record(), "scope": {"nested": [{"value": last_value}]}}
    expected = canonical_bytes({"ev-one": last})
    assert first == last
    assert canonical_bytes(merge_original_records({"ev-one": first}, {"ev-one": last})) == expected
    assert canonical_bytes(packet_original_records({"units": [first, last]})) == expected
    result = history_original_records([{"role": "user", "content": {"units": [first]}},
        {"type": "function_call_output", "output": {"units": [last]}}])
    assert canonical_bytes(result) == expected
    result["ev-one"]["scope"]["nested"][0]["value"] = "changed output"
    assert canonical_bytes({"ev-one": last}) == expected
