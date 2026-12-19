"""Single-header access preserves isolation without copying an unrelated registry."""

from copy import deepcopy

import pytest
from test_research_captures import capture
from test_research_library import snapshot

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.guide_authoring import ApprovedLoreTarget, _target_labels
from pipeline.research.guide_correction_inputs import ParentInputProblem, _restore_records
from pipeline.research.library import SourceLibrary


def forbid_registry_copy(_self):
    raise AssertionError("A single-document operation copied the entire registry")


def test_header_lookup_is_equivalent_and_nested_mutations_remain_detached(monkeypatch):
    library = SourceLibrary([snapshot(), snapshot(source_id="other", url="https://warcraft.wiki.gg/wiki/Other")])
    original = library.documents
    view = library.view_digest
    monkeypatch.setattr(SourceLibrary, "documents", property(forbid_registry_copy))
    for key, value in original.items():
        assert library.has_document(key)
        assert library.document_header(key) == value
        changed = library.document_header(key)
        changed["outline"].append("Injected")
        changed["limitations"].clear()
        changed["name"] = "Injected"
        assert library.document_header(key) == value
    assert not library.has_document("foreign")
    with pytest.raises(KeyError):
        library.document_header("foreign")
    assert library.view_digest == view
    monkeypatch.undo()
    returned = library.documents
    returned.clear()
    assert library.documents == original


def test_restore_batch_preserves_exact_records_and_rejects_outside_view_without_registry_copies(tmp_path, monkeypatch):
    store = CaptureStore(tmp_path / "objects")
    cap = capture(store)
    store.put_capture(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=(cap.digest,)))
    doc = next(iter(library.documents))
    row = library.read(doc, selection="b0", max_chars=9)["units"][0]
    original = deepcopy(library.record(row["evidence_id"]))
    pointer = library.pointer_for(row["evidence_id"])
    view = library.view_digest
    monkeypatch.setattr(SourceLibrary, "documents", property(forbid_registry_copy))
    _restore_records(library, [row, row, row])
    assert library.record(row["evidence_id"]) == original
    assert library.pointer_for(row["evidence_id"]) == pointer
    assert library.view_digest == view
    with pytest.raises(ParentInputProblem, match="outside_admitted_view"):
        _restore_records(library, [{**row, "document_id": "foreign"}])
    with pytest.raises(ParentInputProblem, match="scope_mismatch"):
        _restore_records(library, [{**row, "headings": ["Injected"]}])


def test_target_labels_preserve_source_name_and_link_witnesses_without_registry_copies(monkeypatch):
    library = SourceLibrary([snapshot(parse_html='<p><a href="/wiki/Grove">Woodland</a> trees.</p>',
        section_blocks=[{"section_role": "lead", "text": "Woodland trees."}])])
    doc = next(iter(library.documents))
    row = library.read(doc)["units"][0]
    target = ApprovedLoreTarget(id="grove", wiki_url="https://warcraft.wiki.gg/wiki/Grove",
        evidence_ids=[row["evidence_id"]])
    expected = _target_labels(target, library, target.evidence_ids)
    assert "Grove" in expected
    original = deepcopy(library.record(row["evidence_id"]))
    monkeypatch.setattr(SourceLibrary, "documents", property(forbid_registry_copy))
    assert _target_labels(target, library, target.evidence_ids * 3) == expected
    assert library.record(row["evidence_id"]) == original
