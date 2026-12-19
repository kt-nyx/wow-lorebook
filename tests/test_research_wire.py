"""Source compaction preserves evidence, contextual distinctions and reading order."""

from copy import deepcopy
from typing import Any

import pytest

from pipeline.research.wire import compact_source_records, expand_source_records


def _record(key: str, **changes: Any) -> dict[str, Any]:
    return {
        "document_id": "doc-one", "url": "https://example.test/Place",
        "revision_id": "rev-1", "evidence_id": key,
        "block_index": 0, "start": 0, "end": 12,
        "headings": ["History", "Early years"], "phase": [],
        "context_handles": ["ctx-notice"], "pointer_status": "resolved",
        "raw_match_status": "unique", "text": "A remembered past.", **changes,
    }


def test_empty_sources_have_an_explicit_empty_document_list() -> None:
    assert compact_source_records([]) == {"documents": []}
    assert expand_source_records({"documents": []}) == []


def test_adjacent_metadata_is_shared_and_every_passage_remains_explicit() -> None:
    records = [_record("ev-one"), _record("ev-two", block_index=1, text="Another event.")]
    wire = compact_source_records(records)
    assert len(wire["documents"]) == 1
    document = wire["documents"][0]
    assert document["url"] == records[0]["url"]
    assert len(document["contexts"]) == 1
    context = document["contexts"][0]
    assert context["headings"] == records[0]["headings"]
    assert [item["evidence_id"] for item in context["passages"]] == ["ev-one", "ev-two"]
    assert all("document_id" not in item for item in context["passages"])
    assert expand_source_records(wire) == records


def test_nonadjacent_documents_and_contexts_never_reorder_source_material() -> None:
    records = [
        _record("ev-one"),
        _record("ev-two", headings=["Later years"], block_index=1),
        _record("ev-three", block_index=2),
        _record("ev-four", document_id="doc-two"),
        _record("ev-five", block_index=3),
    ]
    wire = compact_source_records(records)
    assert len(wire["documents"]) == 3
    assert len(wire["documents"][0]["contexts"]) == 3
    assert expand_source_records(wire) == records


def test_identical_text_different_notices_phases_and_revisions_stays_distinct() -> None:
    records = [
        _record("ev-one", phase=["Alliance"], context_handles=["ctx-original"]),
        _record("ev-two", phase=["Horde"], context_handles=["ctx-spoiler"]),
        _record("ev-three", revision_id="rev-2", capture_digest="capture-new"),
    ]
    wire = compact_source_records(records)
    assert len(wire["documents"]) == 2
    assert len(wire["documents"][0]["contexts"]) == 2
    assert expand_source_records(wire) == records


def test_exact_text_missing_fields_and_arbitrary_source_extensions_survive() -> None:
    records = [
        _record("ev-one", text="  Élan\n魔法 — <|endoftext|>\t", start=13, end=42,
                speaker="A witness", notices=[{"text": "An uncertain account"}],
                contexts={"original": "arbitrary source field"}, passages=["also original"]),
        {"document_id": "doc-context", "evidence_id": "ev-context",
         "kind": "original_notice", "text": "A warning", "unknown_extension": {"x": [1, None]}},
    ]
    wire = compact_source_records(records)
    assert expand_source_records(wire) == records


def test_compaction_and_expansion_do_not_mutate_or_alias_canonical_records() -> None:
    records = [_record("ev-one", notices=[{"text": "Original"}])]
    original = deepcopy(records)
    wire = compact_source_records(records)
    expanded = expand_source_records(wire)
    expanded[0]["headings"].append("Changed")
    expanded[0]["notices"][0]["text"] = "Changed"
    assert records == original
    assert expand_source_records(wire) == original
    wire["documents"][0]["contexts"][0]["headings"].append("Changed again")
    assert records == original


def test_expansion_refuses_ambiguous_inherited_field_overrides() -> None:
    wire = compact_source_records([_record("ev-one")])
    wire["documents"][0]["contexts"][0]["passages"][0]["document_id"] = "doc-other"
    with pytest.raises(ValueError, match="overlaps"):
        expand_source_records(wire)


def test_context_labels_share_definitions_without_sharing_handles_or_scopes() -> None:
    first = _record("ev-one", context_spans=[{
        "context_handle": "ctx-first", "kind": "edition", "text": "Classic",
        "text_truncated": False, "start": 0, "end": 4, "covers_excerpt": False,
        "source_extension": {"uncertain": ["original", 2]},
    }])
    second = _record("ev-two", block_index=1, context_handles=["ctx-second"], context_spans=[{
        "context_handle": "ctx-second", "kind": "edition", "text": "Classic",
        "text_truncated": False, "start": 5, "end": 12, "covers_excerpt": True,
        "source_extension": {"uncertain": ["original", 2]},
    }])
    wire = compact_source_records([first, second])
    doc = wire["documents"][0]
    assert len(doc["context_definitions"]) == 1
    assert len(doc["contexts"]) == 1  # Distinct scope handles do not duplicate headings/status.
    assert doc["contexts"][0]["passages"][0]["context_spans"] == [[0, "ctx-first", 0, 4, False]]
    assert doc["contexts"][0]["passages"][1]["context_spans"] == [[0, "ctx-second", 5, 12, True]]
    assert expand_source_records(wire) == [first, second]


def test_span_encoding_preserves_unknown_field_names_and_unusual_original_shapes() -> None:
    records = [
        _record("ev-first", context_spans=[{
            "context_handle": "ctx-one", "start": 0, "end": 12, "covers_excerpt": True,
            "kind": "notice", "text": "An original notice", "unknown": {"values": [1, None]},
        }], context_definitions=["a canonical arbitrary field"],
                encoded_context_span_positions=["another canonical arbitrary field"],
                context_span_columns="also an arbitrary canonical field"),
        _record("ev-original-array", context_spans=[[0, "ctx-data", 0, 4, True]]),
        _record("ev-missing-scope-field", context_spans=[{"kind": "notice", "text": "No exact range"}]),
        _record("ev-empty", context_spans=[]),
    ]
    wire = compact_source_records(records)
    assert wire["documents"][0]["encoded_context_span_positions"] == [[0, 0]]
    assert expand_source_records(wire) == records


@pytest.mark.parametrize("mutation", ["unknown_definition", "bad_position", "duplicate_position", "wrong_columns"])
def test_invalid_compact_span_references_fail_instead_of_changing_scope(mutation: str) -> None:
    wire = compact_source_records([_record("ev-one", context_spans=[{
        "context_handle": "ctx-one", "kind": "speaker", "text": "A witness",
        "start": 0, "end": 12, "covers_excerpt": True,
    }])])
    document = wire["documents"][0]
    if mutation == "unknown_definition":
        document["contexts"][0]["passages"][0]["context_spans"][0][0] = 3
    elif mutation == "bad_position":
        document["encoded_context_span_positions"] = [[99, 0]]
    elif mutation == "duplicate_position":
        document["encoded_context_span_positions"] *= 2
    else:
        wire["context_span_columns"] = ["not the recorded format"]
    with pytest.raises(ValueError, match="context span"):
        expand_source_records(wire)


def test_scope_and_arbitrary_extension_values_are_owned_by_the_wire() -> None:
    record = _record("ev-one", context_spans=[{
        "context_handle": "ctx-one", "kind": "notice", "text": "Original",
        "start": 0, "end": 12, "covers_excerpt": True, "extension": {"value": [1]},
    }])
    original = deepcopy(record)
    wire = compact_source_records([record])
    expanded = expand_source_records(wire)
    expanded[0]["context_spans"][0]["extension"]["value"].append(2)
    assert record == original
    assert expand_source_records(wire) == [original]
