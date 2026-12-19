"""Literal heading hints do not rewrite captures or grant descriptive permission."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from test_guide_aag_descriptive import AagRunner
from test_guide_aag_editorial_text import EditorialRunner
from test_guide_caption import saved_rows
from test_guide_descriptive import basis_inputs
from test_research_capture_library import doc_for, library, saved

from pipeline.research.captures import CaptureStore
from pipeline.research.guide_aag_research import _primary_structure, research_aag_package
from pipeline.research.library import SourceLibrary


def test_malformed_emphasis_heading_is_a_readable_block_local_discovery_lead(tmp_path):
    store = CaptureStore(tmp_path / "objects")
    source = ("==Descriptions==\n===Earlier account===\n{{source}}\n"
        ":''É 🐦 An old account begins here.\n\n===Visitor overview===\n"
        "''The later manual describes reading rooms around an open shaft.''\n\n"
        "==Background==\nAn unrelated historical explanation.")
    capture = saved(store, source, html=False)
    reader = library(store, capture)
    document_id = doc_for(reader, capture)
    before_units = deepcopy(reader._units[document_id])
    before_capture = capture.model_dump(mode="json")
    assert "Visitor overview" not in {heading.text for heading in capture.headings}
    old = _primary_structure(reader, [{"document_id": document_id}])
    assert all("embedded_heading_leads" not in item for item in old[0]["structure"])
    result = _primary_structure(reader, [{"document_id": document_id}], include_embedded_headings=True)
    item, lead = next((item, lead) for item in result[0]["structure"]
        for lead in item.get("embedded_heading_leads", []) if lead["text"] == "===Visitor overview===")
    block = next(row for row in before_units if row["block_id"] == item["block_id"])
    assert block["text"][lead["start"]:lead["end"]] == lead["text"]
    assert lead["start"] == block["text"].index(lead["text"])
    assert lead["offset_basis"] == "normalized_block_text"
    assert lead["status"] == "discovery_lead_only_not_evidence"
    read = reader.read(document_id, item["block_id"], start=lead["start"], max_chars=lead["end"] - lead["start"])
    assert read["units"][0]["text"] == lead["text"]
    assert read["units"][0]["headings"] == item["headings"]
    assert reader.pointer_for(read["units"][0]["evidence_id"]) is not None
    assert reader._units[document_id] == before_units
    assert store.get_capture(capture.digest).model_dump(mode="json") == before_capture


def test_ordinary_parsed_headings_and_legacy_packet_structure_are_unchanged(tmp_path):
    store = CaptureStore(tmp_path / "objects")
    capture = saved(store, "==Description==\nA quiet archive.\n===Reading rooms===\nSix levels of desks.", html=False)
    reader = library(store, capture)
    doc = doc_for(reader, capture)
    documents = [{"document_id": doc}]
    expected = {"document_id": doc, "structure": [{k: unit[k]
        for k in ("block_id", "block_index", "headings", "heading_ids", "kind") if k in unit}
        for unit in reader._units[doc]], "truncated": False}
    assert _primary_structure(reader, documents) == [expected]
    assert _primary_structure(reader, documents, include_embedded_headings=True) == [expected]


def test_embedded_leads_are_bounded_and_do_not_expand_template_text():
    units = [{"block_id": "block:0", "kind": "template", "text": "{{box|\n===Inside a template===\n}}"},
        {"block_id": "block:1", "kind": "paragraph", "text": "\n".join(f"===Heading {i}===" for i in range(80))},
        {"block_id": "block:2", "kind": "paragraph", "text": "===Additional heading==="}]
    reader = SimpleNamespace(_units={"doc-test": units})
    result = _primary_structure(reader, [{"document_id": "doc-test"}], include_embedded_headings=True)
    assert "embedded_heading_leads" not in result[0]["structure"][0]
    assert sum(len(item.get("embedded_heading_leads", [])) for item in result[0]["structure"]) == 32
    assert "embedded_heading_leads" not in result[0]["structure"][2]
    assert all("embedded_heading_leads" not in item for item in
        _primary_structure(reader, [{"document_id": "doc-test"}])[0]["structure"])


def test_scan_boundary_does_not_create_a_heading_or_scan_unbounded_text():
    partial_line = "x\n" + " " * (32768 - len("x\n===Boundary===")) + "===Boundary===not a heading"
    unit = {"block_id": "block:0", "kind": "paragraph", "text": partial_line + "\n" + "x" * 65536 + "\n===Too far==="}
    result = _primary_structure(SimpleNamespace(_units={"doc-test": [unit]}),
        [{"document_id": "doc-test"}], include_embedded_headings=True)
    assert "embedded_heading_leads" not in result[0]["structure"][0]


def test_research_packet_enables_recovery_only_for_new_semantics(monkeypatch):
    from pipeline.research import guide_aag_research

    enabled = []

    def structure(reader, documents, **kwargs):
        enabled.append(kwargs["include_embedded_headings"])
        return _primary_structure(reader, documents, **kwargs)

    monkeypatch.setattr(guide_aag_research, "_primary_structure", structure)
    rows = saved_rows()
    rows[0]["section_blocks"][0]["text"] += (" A bronze bell hangs from the gate."
        " A red banner hangs above the bridge.\n===Embedded overview===\nA descriptive passage follows.")
    packets = {}
    for semantic_version, runner_type in ((2, AagRunner), (3, EditorialRunner)):
        reader = SourceLibrary(deepcopy(rows))
        basis, originals = basis_inputs(reader)
        runner = runner_type(reader)
        research_aag_package(runner, basis, accepted_originals=originals,
            seed_sha256="a" * 64, max_turns=1, semantic_version=semantic_version)
        packets[semantic_version] = runner.calls[0][2]
        if semantic_version == 2:
            assert packets[2]["primary_structure"] == _primary_structure(reader, packets[2]["primary_documents"])
    assert "embedded_heading_leads" not in str(packets[2]["primary_structure"])
    assert enabled == [False, True]
