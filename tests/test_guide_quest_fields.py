from copy import deepcopy

import pytest

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import (
    CaptureStore,
    ContextRecord,
    SourceIdentity,
    SourceRange,
    SourceView,
)
from pipeline.research.guide_quest_fields import project_quest_fields
from pipeline.research.guide_stories import observe_quests
from pipeline.research.normalization import normalize_wikitext

QUEST = "{{Questbox|id=101|side=Both|previous=None|start=[[Warden Lysa]]|description=An old concern.}}"


def make_library(tmp_path, source=QUEST, change=None):
    store = CaptureStore(tmp_path / "sources")
    raw = store.put_raw(source.encode())
    cap = normalize_wikitext(source, identity=SourceIdentity(wiki_id="warcraft-en", page_id=101,
        canonical_title="An Old Concern", canonical_url="https://warcraft.wiki.gg/wiki/An_Old_Concern",
        revision_id=201), raw_object_hash=raw)
    if change:
        cap = change(cap)
    store.put_capture(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)))
    return library, next(iter(library.documents)), cap


def raw_offer(library, doc, **bounds):
    return [row["evidence_id"] for row in library.read(doc, **bounds)["units"]]


def test_complete_raw_questbox_becomes_exact_observable_fields_without_store_mutation(tmp_path, monkeypatch):
    library, doc, cap = make_library(tmp_path)
    offered = raw_offer(library, doc)
    before_offered = offered.copy()
    before_capture = cap.model_dump(mode="json")
    before_view = library.source_view.model_dump(mode="json")
    before_records = deepcopy({eid: library.record(eid) for eid in offered})
    assert observe_quests(library, offered) == []

    def unexpected_write(*args, **kwargs):
        raise AssertionError("projection must not write the source store")

    for method in ("put_raw", "put_capture", "put_view"):
        monkeypatch.setattr(library.store, method, unexpected_write)
    result = project_quest_fields(library, offered)
    assert result.diagnostics == ()
    assert len(result.additional_evidence_ids) == 5
    assert result.original_evidence_ids == frozenset(offered)
    quest, = observe_quests(library, set(offered) | result.additional_evidence_ids)
    assert quest.quest_id == 101 and quest.faction == "shared" and not quest.entry_gaps
    assert quest.giver_text == "[[Warden Lysa]]"
    assert offered == before_offered
    assert {eid: library.record(eid) for eid in offered} == before_records
    assert cap.model_dump(mode="json") == before_capture
    assert library.source_view.model_dump(mode="json") == before_view
    assert {row["field_id"] for row in result.lineage} == {field.id for field in cap.fields}
    for row in result.lineage:
        assert row["original_evidence_id"] in offered
        field_record = library.record(row["field_evidence_id"])
        assert field_record["field_id"] == row["field_id"]
        assert library.resolve(library.pointer_for(row["field_evidence_id"]))["text"] == field_record["text"]


def test_partial_template_and_separate_fragments_cannot_offer_unseen_fields(tmp_path):
    library, doc, _ = make_library(tmp_path)
    offered = raw_offer(library, doc, max_chars=25)
    offered += raw_offer(library, doc, start=25)
    result = project_quest_fields(library, offered)
    assert not result.additional_evidence_ids and not result.original_evidence_ids
    assert {row["code"] for row in result.diagnostics} == {"partial_original_questbox"}


@pytest.mark.parametrize("change_kind", ["missing", "outside-template", "different-locator", "ambiguous-parent"])
def test_unproven_original_field_coordinates_are_skipped(tmp_path, change_kind):
    def change(cap):
        field = cap.fields[0]
        origin = field.origins[0]
        if change_kind == "ambiguous-parent":
            return cap.model_copy(update={"blocks": (*cap.blocks, cap.blocks[0].model_copy(update={"id": "duplicate", "index": 1}))})
        origins = () if change_kind == "missing" else (origin.model_copy(update=(
            {"start": 0, "stop": 1} if change_kind == "outside-template" else {"locator": "elsewhere"})),)
        return cap.model_copy(update={"fields": (field.model_copy(update={"origins": origins}), *cap.fields[1:])})

    library, doc, cap = make_library(tmp_path, "Preamble. " + QUEST, change)
    result = project_quest_fields(library, raw_offer(library, doc))
    assert cap.fields[0].id not in {row["field_id"] for row in result.lineage}
    assert any(row.get("field_id") == cap.fields[0].id for row in result.diagnostics)


def test_multiple_questbox_variants_are_not_coalesced(tmp_path):
    library, doc, _ = make_library(tmp_path, "== Former ==\n" + QUEST + "\n== Present ==\n" + QUEST.replace("101", "202"))
    result = project_quest_fields(library, raw_offer(library, doc))
    assert not result.additional_evidence_ids
    assert result.diagnostics[0]["code"] == "ambiguous_questbox"
    assert result.diagnostics[0]["document_id"] == doc


def test_complete_typed_fields_take_priority_and_suppress_false_partial_diagnostics(tmp_path):
    library, doc, cap = make_library(tmp_path)
    offered = raw_offer(library, doc, max_chars=20)
    typed = {row["evidence_id"] for field in cap.fields
             for row in library.read(doc, selection="field:" + field.id)["units"]}
    offered += list(typed)
    result = project_quest_fields(library, offered)
    assert not result.additional_evidence_ids and not result.diagnostics
    assert len(observe_quests(library, offered)) == 1
    complete_raw = raw_offer(library, doc)
    one_typed = next(iter(typed))
    result = project_quest_fields(library, complete_raw + [one_typed])
    assert one_typed not in result.additional_evidence_ids
    assert len(result.additional_evidence_ids) == len(cap.fields) - 1


def test_canonical_projection_keeps_original_heading_tab_and_version_context(tmp_path):
    def change(cap):
        field = cap.fields[0]
        contexts = (
            ContextRecord(id="old-edition", kind="edition", text="Earlier edition",
                scope=(SourceRange(target_kind="heading", target_id=cap.headings[0].id),)),
            ContextRecord(id="route-tab", kind="tab", text="Alliance account",
                scope=(SourceRange(target_kind="block", target_id=cap.blocks[0].id),)),
            ContextRecord(id="field-fragment", kind="notice", text="Only this digit",
                scope=(SourceRange(target_kind="field", target_id=field.id, start=0, stop=1),)),
        )
        return cap.model_copy(update={"contexts": (*cap.contexts, *contexts)})

    library, doc, cap = make_library(tmp_path, "== Former incarnation ==\n" + QUEST, change)
    result = project_quest_fields(library, raw_offer(library, doc))
    assert not result.diagnostics
    row = next(library.record(eid) for eid in result.additional_evidence_ids
               if library.record(eid)["field_id"] == cap.fields[0].id)
    assert row["headings"] == ["Former incarnation"]
    assert set(row["phase"]) == {"Earlier edition", "Alliance account"}
    spans = {span["text"]: span for span in row["context_spans"]}
    assert spans["Earlier edition"]["covers_excerpt"] and spans["Alliance account"]["covers_excerpt"]
    assert not spans["Only this digit"]["covers_excerpt"]
    assert spans["Only this digit"]["end"] == 1


def test_unoffered_cached_full_read_does_not_rescue_partial_original(tmp_path):
    library, doc, _ = make_library(tmp_path)
    raw_offer(library, doc)
    partial = raw_offer(library, doc, max_chars=15)
    assert not project_quest_fields(library, partial).additional_evidence_ids
