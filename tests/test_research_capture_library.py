"""Frozen captures reopen as exact passages with local source qualifications."""

import json
from pathlib import Path

import pytest

from pipeline.generate.saved_evidence import SavedEvidence
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import (
    CaptureStore,
    ContextOrigin,
    ContextRecord,
    FieldRecord,
    SourceCaptureV1,
    SourceIdentity,
    SourceRange,
    SourceView,
    import_legacy_file,
)
from pipeline.research.library import SourceLibrary
from pipeline.research.normalization import normalize_html, normalize_wikitext

IDENTITY = SourceIdentity(
    wiki_id="warcraft_wiki_en",
    page_id=12,
    revision_id=34,
    canonical_title="Observed page",
    canonical_url="https://warcraft.wiki.gg/wiki/Observed_page",
)


def saved(store: CaptureStore, text: str, *, html: bool = True) -> SourceCaptureV1:
    digest = store.put_raw(text.encode("utf-8"))
    normalizer = normalize_html if html else normalize_wikitext
    cap = normalizer(text, identity=IDENTITY, raw_object_hash=digest)
    store.put_capture(cap)
    return cap


def library(store: CaptureStore, *caps: SourceCaptureV1, bindings=None) -> CaptureLibrary:
    return CaptureLibrary(
        store, SourceView(capture_digests=tuple(cap.digest for cap in caps)), bindings=bindings
    )


def doc_for(reader: CaptureLibrary, cap: SourceCaptureV1) -> str:
    return next(
        doc for doc, header in reader.documents.items() if header["capture_digest"] == cap.digest
    )


@pytest.mark.parametrize("infobox,expected,origin", [
    ({"_title": "The Original Opening"}, "The Original Opening", "infobox_title"),
    ({}, "Observed Quest", "url_title_unverified"),
])
def test_legacy_discovery_uses_article_title_without_relabeling_its_owner(tmp_path, infobox, expected, origin):
    row = {"source_id": "quest-source", "revision_id": "quest-revision", "entity_id": "zone-owner",
           "entity_type": "zone", "name": "Owner region", "auxiliary_role": "quest_profile",
           "url": "https://warcraft.wiki.gg/wiki/Observed_Quest", "infobox": infobox,
           "section_blocks": [{"text": "This source describes an opening.", "section_role": "Description"}]}
    path = tmp_path / "sources.json"
    path.write_text(json.dumps([row]))
    store = CaptureStore(tmp_path / "store")
    imported = import_legacy_file(path, store)
    view = SourceView(capture_digests=(imported.entries[0].capture_digest,), legacy_resolvers=imported.entries)
    reader = CaptureLibrary(store, view)
    header = next(iter(reader.documents.values()))
    assert header["name"] == expected and header["name_origin"] == origin
    assert header["owner_name"] == "Owner region" and header["page_id"] == "zone-owner"
    assert reader.search(expected, 1)[0]["document_id"] == header["document_id"]


def test_legacy_known_section_roles_remain_selectable_without_invented_ancestry(tmp_path):
    row = {"source_id": "region", "revision_id": "r1", "entity_id": "zone-region", "entity_type": "zone",
           "name": "A region", "url": "https://warcraft.wiki.gg/wiki/A_region", "section_blocks": [
               {"section_role": "lead", "text": "A seed introduction."},
               {"section_role": "History", "text": "Ancient public history."},
               {"parent_section_role": "History", "section_role": "Cataclysm", "text": "The land is being reclaimed."},
               {"parent_section_role": "History", "section_role": "Later era", "text": "A subsequent development."},
           ]}
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps([row]))
    store = CaptureStore(tmp_path / "store")
    imported = import_legacy_file(path, store)
    view = SourceView(capture_digests=(imported.entries[0].capture_digest,), legacy_resolvers=imported.entries)
    reader = CaptureLibrary(store, view)
    doc = next(iter(reader.documents))
    before = store.get_capture(imported.entries[0].capture_digest)
    assert before.headings == ()
    assert reader.documents[doc]["outline"] == ["lead", "History", "Cataclysm", "Later era"]
    old_reader = SourceLibrary([row])
    old_doc = next(iter(old_reader.documents))
    history = reader.read(doc, selection="History")
    assert [unit["text"] for unit in history["units"]] == [unit["text"] for unit in old_reader.read(old_doc, selection="History")["units"]]
    chapter = reader.read(doc, selection="Cataclysm")["units"][0]
    assert chapter["text"] == "The land is being reclaimed." and chapter["block_index"] == 2
    assert chapter["headings"] == ["History", "Cataclysm"] and chapter["heading_ids"] == []
    assert "full ancestry unavailable" in reader.documents[doc]["outline_provenance"]
    assert "heading_ancestry_complete" not in chapter  # No repeated per-passage metadata.
    assert {span["text"] for span in chapter["context_spans"]} == {"History", "Cataclysm"}
    assert reader.read(doc, selection="Unknown invented chapter")["units"] == []
    pointer = reader.pointer_for(chapter["evidence_id"])
    assert pointer and store.resolve(pointer, view) == chapter["text"]
    assert store.get_capture(imported.entries[0].capture_digest) == before
    reopened = CaptureLibrary(CaptureStore(tmp_path / "store"), store.get_view(view.digest))
    assert reopened.read(doc, selection="Cataclysm")["units"][0] == chapter
    assert reader.documents[doc]["limitations"]


def test_restart_preserves_unicode_pointers_and_both_revisions(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "<p>  Élan 🐉 lives here.  </p>")
    later = cap.model_copy(update={"identity": IDENTITY.model_copy(update={"revision_id": 35})})
    store.put_capture(later)
    reader = library(store, cap, later)
    doc = doc_for(reader, cap)
    unit = reader.read(doc, selection=0, start=2, max_chars=6)["units"][0]
    pointer = reader.pointer_for(unit["evidence_id"])
    assert pointer is not None
    assert unit["text"] == "Élan 🐉"
    assert pointer.source_id == "mw:warcraft_wiki_en:12"
    assert pointer.revision_id == "mw:34"
    assert pointer.locator.startswith(f"capture:{cap.digest}/block:0:2:8")
    assert reader.resolve(pointer)["text"] == unit["text"]
    restarted = SourceLibrary.from_view(
        CaptureStore(tmp_path), store.get_view(reader.source_view_ref)
    )
    assert restarted.view_digest == reader.view_digest
    assert restarted.resolve(pointer)["text"] == "Élan 🐉"
    later_unit = restarted.read(doc_for(reader, later))["units"][0]
    assert restarted.pointer_for(later_unit["evidence_id"]).revision_id == "mw:35"


def test_inline_context_is_relative_to_each_excerpt_and_never_global(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(store, '<p>Before <span data-edition="Classic">old era</span> after.</p>')
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    whole = reader.read(doc)["units"][0]
    assert whole["phase"] == []
    span = next(span for span in whole["context_spans"] if span["kind"] == "edition")
    assert (span["start"], span["end"]) == (7, 14)
    assert span["text"] == "Classic" and span["text_truncated"] is False
    assert span["covers_excerpt"] is False
    old = reader.read(doc, start=7, max_chars=7)["units"][0]
    assert old["phase"] == ["Classic"]
    assert old["context_spans"][0]["start"] == 0
    assert old["context_spans"][0]["end"] == 7
    after = reader.read(doc, start=15)["units"][0]
    assert after["phase"] == [] and after["context_spans"] == []
    overlap = reader.read(doc, start=10, max_chars=8)["units"][0]
    assert overlap["phase"] == []
    assert overlap["context_spans"][0]["end"] == 4
    context = reader.read_context(span["context_handle"])["units"][0]
    assert context["text"] == "Classic" and context["block_ids"] == [whole["block_id"]]
    assert not any(key in context for key in ("origins", "scope", "members"))


def test_partial_capture_reference_and_original_note_are_readable(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(
        store,
        '== History ==\nA report.<ref name="n">Original Élan note [[Other|source]].</ref>\n\nSafe prose.',
        html=False,
    )
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    result = reader.read(doc)
    assert result["content_status"] == "partial"
    assert "template_expansion" in result["missing_capabilities"]
    assert result["limitations"] == list(cap.context_warnings)
    report = next(unit for unit in result["units"] if "A report." in unit["text"])
    context = next(
        reader.read_context(handle)["units"][0]
        for handle in report["context_handles"]
        if reader.read_context(handle)["units"][0]["kind"] == "source_reference"
    )
    assert "Original Élan note source." in context["text"]
    assert context["block_ids"]
    assert context["links"][0]["url"] == "https://warcraft.wiki.gg/wiki/Other"
    note = reader.read(doc, selection=context["block_ids"][0])["units"][0]
    assert reader.pointer_for(note["evidence_id"]) is not None
    assert all(reader.pointer_for(unit["evidence_id"]) is not None for unit in result["units"])


def test_links_preserve_sparse_indices_duplicate_occurrences_kind_and_origin(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(store, '<p><a href="/wiki/Other">Other</a> <a href="/wiki/Other">Other</a></p>')
    block = cap.blocks[0].model_copy(update={"index": 7})
    cap = cap.model_copy(update={"blocks": (block,)})
    store.put_capture(cap)
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    links = reader.list_links(doc)
    assert len(links) == 2
    assert [link["block_index"] for link in links] == [7, 7]
    assert all(link["kind"] == "inline" and link["origins"] for link in links)
    assert links[0]["start"] != links[1]["start"]
    unit = reader.read(doc, selection=7)["units"][0]
    assert "/block:7:" in reader.pointer_for(unit["evidence_id"]).locator
    assert reader.read(doc, selection=block.id)["units"][0]["block_index"] == 7


def test_fields_have_direct_exact_ranges_but_do_not_enter_prose_search(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "<p>Ordinary prose.</p>")
    cap = cap.model_copy(
        update={
            "fields": (
                FieldRecord(id="template:speaker", group="Infobox", name="speaker", text="Élan 🐉"),
            )
        }
    )
    store.put_capture(cap)
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    unit = reader.read(doc, selection="field:template:speaker", max_chars=6)["units"][0]
    assert reader.resolve(reader.pointer_for(unit["evidence_id"]))["text"] == "Élan 🐉"
    assert reader.search("Élan") == []
    assert reader.documents[doc]["field_inventory"]["items"] == [
        {"id": "template:speaker", "group": "Infobox", "name": "speaker"}
    ]
    assert reader.read(doc)["units"][0]["text"] == "Ordinary prose."


def test_binding_changes_reader_digest_without_changing_source_view_and_defaults_related(
    tmp_path: Path,
):
    store = CaptureStore(tmp_path)
    cap = saved(store, "<p>Page prose.</p>")
    plain = library(store, cap)
    bound = library(
        store,
        cap,
        bindings={
            cap.digest: CaptureBinding(
                project_page_id="zone-observed", source_role="primary", entity_type="zone"
            )
        },
    )
    related = library(store, cap, bindings={cap.digest: {"project_page_id": "zone-observed"}})
    assert plain.source_view_ref == bound.source_view_ref == related.source_view_ref
    assert len({plain.view_digest, bound.view_digest, related.view_digest}) == 3
    assert next(iter(related.documents.values()))["source_role"] == "related_lore"
    assert bound.metadata("zone-observed")["kind"] == "zone"
    with pytest.raises(ValueError, match="No primary"):
        related.metadata("zone-observed")
    with pytest.raises(ValueError, match="outside"):
        library(store, cap, bindings={"0" * 64: {}})


def legacy_row(**changes):
    row = {
        "entity_id": "zone-observed",
        "entity_type": "zone",
        "name": "Legacy name",
        "source_id": "src-old",
        "revision_id": "mw:3",
        "url": "https://warcraft.wiki.gg/wiki/Legacy",
        "section_blocks": [{"text": "Historical Élan prose.", "section_role": "lead"}],
        "infobox": {"Type": "Zone"},
        "categories": ["Zones"],
        "internal_marker": "WRAPPERSECRETMARKER",
    }
    row.update(changes)
    return row


@pytest.mark.parametrize("field_id,value", [("infobox:_title", "Élan 🐉"), ("quest_record:start_anchor", "The invitation")])
def test_legacy_fields_preserve_supported_historical_locators_and_raw_origins(
    tmp_path: Path, field_id: str, value: str,
):
    row = legacy_row(infobox={"_title": "Élan 🐉", "Type": "Zone"},
                     quest_record={"start_anchor": "The invitation"})
    path = tmp_path / "sources.json"
    path.write_text(json.dumps([row], ensure_ascii=False), encoding="utf-8")
    store = CaptureStore(tmp_path / "objects")
    imported = import_legacy_file(path, store)
    selected = imported.select(imported.entries[0].key)
    view = SourceView(capture_digests=(selected.capture_digest,), legacy_resolvers=(selected,))
    reader = CaptureLibrary(store, view)
    doc = next(iter(reader.documents))
    capture_before = store.get_capture(selected.capture_digest)
    field_before = next(field for field in capture_before.fields if field.id == field_id)
    assert field_before.origins[0].raw_sha256 == imported.original_file_sha256
    assert field_before.origins[0].locator.startswith("$[0]." + field_before.group)
    result = reader.read(doc, selection="field:" + field_id)
    unit = result["units"][0]
    assert unit["text"] == value
    assert unit["pointer_status"] == "resolved"
    old = SavedEvidence([row])
    expected = old.excerpt(old.captures[0], "field:" + field_id).pointer
    assert reader.pointer_for(unit["evidence_id"]) == expected
    assert store.resolve(expected, view) == value
    assert reader.read(doc)["units"][0]["pointer_status"] == "resolved"
    assert store.get_capture(selected.capture_digest) == capture_before
    reopened = CaptureLibrary(CaptureStore(tmp_path / "objects"), store.get_view(view.digest))
    again = reopened.read(doc, selection="field:" + field_id)["units"][0]
    assert again == unit


def test_legacy_selected_wrapper_preserves_old_pointer_and_never_indexes_binding_field(
    tmp_path: Path,
):
    first = legacy_row()
    second = legacy_row(categories=["Classic zones"], parent_zone_id="zone-conflicting-owner")
    path = tmp_path / "source_snapshots.json"
    path.write_text(json.dumps([first, second], ensure_ascii=False), encoding="utf-8")
    store = CaptureStore(tmp_path / "store")
    imported = import_legacy_file(path, store)
    selected = imported.select(imported.entries[0].key, imported.entries[0].wrapper_sha256)
    view = SourceView(
        capture_digests=tuple(entry.capture_digest for entry in imported.entries),
        legacy_resolvers=(selected,),
    )
    reader = CaptureLibrary(store, view)
    old = SavedEvidence([first])
    pointer = old.excerpt(old.captures[0], "block:0").pointer
    selected_doc = next(
        doc for doc, h in reader.documents.items() if h["capture_digest"] == selected.capture_digest
    )
    other_doc = next(doc for doc in reader.documents if doc != selected_doc)
    unit = reader.read(selected_doc)["units"][0]
    assert reader.pointer_for(unit["evidence_id"]) == pointer
    assert reader.resolve(pointer)["document_id"] == selected_doc
    assert reader.metadata("zone-observed")["parent_zone_id"] is None
    assert reader.read(other_doc)["units"][0]["pointer_status"] == "ambiguous_legacy_context"
    with pytest.raises(ValueError, match="selected document"):
        reader.resolve(pointer, document_id=other_doc)
    assert reader.search("WRAPPERSECRETMARKER") == []
    assert "WRAPPERSECRETMARKER" not in str(reader.orientation("zone-observed"))
    with pytest.raises(ValueError, match="internal"):
        reader.read(selected_doc, selection="field:legacy:original_wrapper")
    reopened = CaptureLibrary(CaptureStore(tmp_path / "store"), store.get_view(view.digest))
    assert reopened.resolve(pointer)["text"] == "Historical Élan prose."


def test_unselected_legacy_collisions_stay_ambiguous_in_both_import_orders(tmp_path: Path):
    first, second = legacy_row(), legacy_row(categories=["Classic zones"])
    old = SavedEvidence([first])
    pointer = old.excerpt(old.captures[0], "block:0").pointer
    for index, rows in enumerate(([first, second], [second, first])):
        path = tmp_path / f"sources-{index}.json"
        path.write_text(json.dumps(rows), encoding="utf-8")
        store = CaptureStore(tmp_path / f"store-{index}")
        imported = import_legacy_file(path, store)
        reader = CaptureLibrary(
            store,
            SourceView(capture_digests=tuple(entry.capture_digest for entry in imported.entries)),
        )
        with pytest.raises(ValueError, match="ambiguous_legacy_context"):
            reader.resolve(pointer)
        assert all(
            reader.read(doc)["units"][0]["pointer_status"] == "ambiguous_legacy_context"
            for doc in reader.documents
        )
        assert len(reader.manifest()["ambiguous_legacy_contexts"]) == 1


def test_context_text_pages_independently_without_debug_origins(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "<p>Page prose.</p>")
    context = ContextRecord(
        id="speaker",
        kind="speaker",
        text="A very long speaker label",
        scope=(SourceRange(target_kind="block", target_id=cap.blocks[0].id),),
    )
    cap = cap.model_copy(update={"contexts": (context,), "context_edges": ()})
    store.put_capture(cap)
    reader = library(store, cap)
    unit = reader.read(doc_for(reader, cap))["units"][0]
    handle = unit["context_handles"][0]
    first = reader.read_context(handle, max_chars=6)
    second = reader.read_context(handle, max_chars=100, start=first["next_start"])
    assert first["units"][0]["text"] + second["units"][0]["text"] == context.text
    assert first["unread"] > 0 and second["unread"] == 0


def test_heading_occurrences_are_distinct_and_source_labels_cannot_set_project_identity(
    tmp_path: Path,
):
    store = CaptureStore(tmp_path)
    cap = saved(store, "<h2>History</h2><p>First.</p><h2>History</h2><p>Second.</p>")
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    second = reader.read(doc, selection=cap.headings[1].id)["units"]
    assert [unit["text"] for unit in second] == ["Second."]
    assert next(iter(reader.documents.values()))["page_id"] is None
    with pytest.raises(ValueError, match="No primary"):
        reader.metadata(IDENTITY.source_id)


def test_field_only_quest_discovery_inventory_and_distinct_original_dialogue(tmp_path: Path):
    store = CaptureStore(tmp_path)
    title = "A Quiet Request"
    raw = {
        "title": title,
        "Description": "Élan 🐉 needs your help.",
        "Completion": "Your work has brought peace.",
    }
    digest = store.put_raw(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    fields = tuple(
        FieldRecord(
            id=name,
            group="Quest",
            name=name,
            text=raw[name],
            origins=(ContextOrigin(raw_sha256=digest, locator_kind="json", locator=f"$.{name}"),),
        )
        for name in ("Description", "Completion")
    )
    contexts = tuple(
        ContextRecord(
            id=f"phase:{name}",
            kind="quest_phase",
            text=name,
            scope=(SourceRange(target_kind="field", target_id=name),),
            origins=(ContextOrigin(raw_sha256=digest, locator_kind="json", locator=f"$.{name}"),),
        )
        for name in ("Description", "Completion")
    )
    cap = SourceCaptureV1(
        identity=IDENTITY.model_copy(update={"canonical_title": title}),
        acquisition_format="revision_wikitext",
        parser_version="field_fixture.v1",
        content_status="partial",
        raw_object_refs=(digest,),
        context_warnings=("Template rendering is unavailable.",),
        missing_capabilities=("template_expansion",),
        fields=fields,
        contexts=contexts,
    )
    store.put_capture(cap)
    reader = library(store, cap)
    found = reader.search(title)
    assert len(found) == 1 and found[0]["field_only"] is True
    assert found[0]["exact_title_match"] is True
    doc = found[0]["document_id"]
    inventory = found[0]["field_inventory"]
    assert inventory["result_complete"] is True
    assert [item["name"] for item in inventory["items"]] == ["Description", "Completion"]
    assert not any("text" in item or "value" in item for item in inventory["items"])
    description = reader.read(doc, selection="field:Description", max_chars=6)
    completion = reader.read(doc, selection="field:Completion")
    assert description["units"][0]["text"] == "Élan 🐉"
    assert description["units"][0]["field_name"] == "Description"
    assert description["units"][0]["phase"] == ["Description"]
    assert completion["units"][0]["phase"] == ["Completion"]
    assert description["limitations"] == ["Template rendering is unavailable."]
    assert description["missing_capabilities"] == ["template_expansion"]
    assert (
        reader.resolve(reader.pointer_for(description["units"][0]["evidence_id"]))["text"]
        == "Élan 🐉"
    )
    assert (
        reader.resolve(reader.pointer_for(completion["units"][0]["evidence_id"]))["text"]
        == raw["Completion"]
    )
    assert reader.read(doc)["units"] == []
    assert reader.search("brought peace") == []


def test_field_inventory_is_bounded_and_continues_without_field_values(tmp_path: Path):
    store = CaptureStore(tmp_path)
    cap = saved(store, "<p>Prose.</p>")
    cap = cap.model_copy(
        update={
            "fields": tuple(
                FieldRecord(
                    id=f"field:{i}", group="Quest", name=f"Name {i}", text="PRIVATE FIELD VALUE"
                )
                for i in range(23)
            )
        }
    )
    store.put_capture(cap)
    reader = library(store, cap)
    doc = doc_for(reader, cap)
    first = reader.documents[doc]["field_inventory"]
    assert len(first["items"]) == 20
    assert first["result_complete"] is False and first["next_start"] == 20
    last = reader.field_inventory(doc, first["next_start"])
    assert len(last["items"]) == 3 and last["result_complete"] is True
    assert "PRIVATE FIELD VALUE" not in str(first) + str(last)
    assert reader.read(doc)["field_inventory"] == first
