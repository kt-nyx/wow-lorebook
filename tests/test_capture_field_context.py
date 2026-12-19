"""Separate field reads keep only parent context proven by original coordinates."""

from copy import deepcopy

import pytest
from test_research_capture_library import doc_for, library, saved

from pipeline.research.captures import CaptureStore, ContextRecord, SourceRange


def test_field_read_preserves_nested_parent_headings_and_exact_original_identity(tmp_path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "== History ==\n=== Former incarnation ===\n"
        "{{Infobox instance|type=Raid}}\n== Present ==\n{{Infobox instance|type=Dungeon}}", html=False)
    original_capture = cap.model_dump(mode="json")
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    former, present = cap.fields
    old_unit = deepcopy(reader._field_units[doc][former.id])
    old_unit.update(headings=[], heading_ids=[])
    old_unit.pop("parent_context_status")
    old_unit.pop("parent_block_id")
    old = reader._issue(doc, old_unit, 0, len(former.text))
    old_pointer = reader.pointer_for(old["evidence_id"])
    historical = reader.read(doc, selection="field:" + former.id)["units"][0]
    current = reader.read(doc, selection="field:" + present.id)["units"][0]
    assert historical["headings"] == ["History", "Former incarnation"]
    assert historical["heading_ids"] == [cap.headings[0].id, cap.headings[1].id]
    assert current["headings"] == ["Present"]
    assert historical["parent_context_status"] == current["parent_context_status"] == "resolved"
    assert historical["parent_block_id"] != current["parent_block_id"]
    assert historical["text"] == old["text"] == "Raid"
    assert historical["evidence_id"] == old["evidence_id"]
    assert reader.pointer_for(historical["evidence_id"]) == old_pointer
    assert reader.resolve(old_pointer, document_id=doc)["text"] == "Raid"
    assert store.get_capture(cap.digest).model_dump(mode="json") == original_capture
    assert historical["content_status"] == "partial"
    assert "template_expansion" in reader.documents[doc]["missing_capabilities"]


def test_heading_scoped_edition_is_forwarded_but_partial_context_is_not_widened(tmp_path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "== History ==\n=== Earlier account ===\n{{Infobox instance|type=Raid}}", html=False)
    field, block = cap.fields[0], cap.blocks[0]
    contexts = (
        ContextRecord(id="edition", kind="edition", text="Earlier edition",
            scope=(SourceRange(target_kind="heading", target_id=cap.headings[0].id),)),
        ContextRecord(id="partial-field", kind="notice", text="Only this fragment",
            scope=(SourceRange(target_kind="field", target_id=field.id, start=1, stop=3),)),
        ContextRecord(id="other-block-fragment", kind="notice", text="Outside this value",
            scope=(SourceRange(target_kind="block", target_id=block.id, start=0, stop=5),)),
    )
    cap = cap.model_copy(update={"contexts": (*cap.contexts, *contexts)})
    store.put_capture(cap)
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    whole = reader.read(doc, selection="field:" + field.id)["units"][0]
    spans = {span["text"]: span for span in whole["context_spans"]}
    assert spans["Earlier edition"]["covers_excerpt"]
    assert (spans["Only this fragment"]["start"], spans["Only this fragment"]["end"]) == (1, 3)
    assert not spans["Only this fragment"]["covers_excerpt"]
    assert "Outside this value" not in spans
    assert whole["phase"] == ["Earlier edition"]
    middle = reader.read(doc, selection="field:" + field.id, start=1, max_chars=2)["units"][0]
    assert {span["text"] for span in middle["context_spans"]} >= {"Earlier edition", "Only this fragment"}
    assert next(span for span in middle["context_spans"] if span["text"] == "Only this fragment")["covers_excerpt"]


@pytest.mark.parametrize("origin_change", ["missing", "different-locator", "different-kind", "different-range"])
def test_unknown_parent_never_borrows_a_nearby_heading(tmp_path, origin_change):
    store = CaptureStore(tmp_path)
    cap = saved(store, "== Former incarnation ==\n{{Infobox instance|type=Raid}}", html=False)
    field = cap.fields[0]
    origin = field.origins[0]
    if origin_change == "missing":
        origins = ()
    else:
        change = {"different-locator": {"locator": "another-source-location"},
                  "different-kind": {"locator_kind": "dom"},
                  "different-range": {"start": 0, "stop": 1}}[origin_change]
        origins = (origin.model_copy(update=change),)
    cap = cap.model_copy(update={"fields": (field.model_copy(update={"origins": origins}),)})
    store.put_capture(cap)
    reader = library(store, cap)
    value = reader.read(doc_for(reader, cap), selection="field:" + field.id)["units"][0]
    assert value["parent_context_status"] == "unavailable"
    assert value["parent_block_id"] is None and value["headings"] == value["heading_ids"] == []
    assert value["text"] == "Raid" and value["pointer_status"] == "resolved"


def test_ambiguous_enclosing_blocks_do_not_choose_a_parent_by_order(tmp_path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "== Former incarnation ==\n{{Infobox instance|type=Raid}}", html=False)
    duplicate = cap.blocks[0].model_copy(update={"id": "block:other", "index": 1, "section_id": None})
    cap = cap.model_copy(update={"blocks": (*cap.blocks, duplicate)})
    store.put_capture(cap)
    reader = library(store, cap)
    value = reader.read(doc_for(reader, cap), selection="field:" + cap.fields[0].id)["units"][0]
    assert value["parent_context_status"] == "ambiguous"
    assert value["headings"] == [] and value["parent_block_id"] is None


@pytest.mark.parametrize("heading,expected", [("Former incarnation", None), (None, "raid")])
def test_field_only_child_type_qualification_respects_forwarded_original_scope(tmp_path, heading, expected):
    from pipeline.research.guide_entries import GuideEntries, resolve_child_metadata
    from pipeline.research.guide_research import select_guide_sources
    from pipeline.research.projection import PageMetadata

    store = CaptureStore(tmp_path)
    cap = saved(store, ("== " + heading + " ==\n" if heading else "") + "{{Infobox instance|type=Raid}}", html=False)
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    value = reader.read(doc, selection="field:" + cap.fields[0].id)["units"][0]
    ids = frozenset([value["evidence_id"]])  # No body read can rescue lost field context.
    entries = GuideEntries(None, None, (), {}, (), ids, frozenset([doc]),
        select_guide_sources(reader, offered_evidence_ids=ids, required_evidence_ids=ids), (), ())
    child = PageMetadata("instance-observed-page", "instance", "Observed page", cap.identity.canonical_url,
                         parent_zone_id="zone-region")
    result = resolve_child_metadata([child], entries=entries, library=reader)
    assert result.child_guides[0].instance_type == expected
    assert bool(result.gaps) == (expected is None)
