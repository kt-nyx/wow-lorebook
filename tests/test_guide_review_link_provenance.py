"""Selected destinations retain their original link edge in the source review."""

from copy import deepcopy

import pytest
from test_guide_authoring import draft_for, plain_page, plan_for, sources
from test_guide_inventory import literal_source
from test_guide_review import ReviewRun, basis_for

from pipeline.research.guide_authoring import finalize_author_draft, selection_from_page
from pipeline.research.guide_review import _selected_wiki_link_bindings, review_guide
from pipeline.research.stage import _offered
from pipeline.research.wire import compact_source_records


def packet_for(units):
    return {"source_records": compact_source_records([
        {key: value for key, value in unit.items() if key != "pointer"} for unit in units])}


def selected_page(url="https://warcraft.wiki.gg/wiki/River_wardens"):
    page = plain_page()
    page.landmarks[0].name = "River wardens"
    page.landmarks[0].wiki_url = url
    return page


def test_source_review_delivers_only_selected_original_links_without_changing_sources(tmp_path):
    library, units = sources(tmp_path, extra_html=(
        "<p><a href='/wiki/River_wardens'>Unsent alias</a> appears only in another original.</p>"))
    page = selected_page()
    selection, plan, _ = plan_for(page, library, units)
    eid = units[0]["evidence_id"]
    draft = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=library, offered_evidence_ids=set(library._records), lore_targets=[])
    basis = basis_for(library, units[:2])  # A different-target link is offered; the same-target extra original is not.
    basis.source_packet = packet_for(units[:2])
    before = deepcopy(basis.source_packet)
    run = ReviewRun(eid)
    run.library = library
    review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    packet = run.calls[0][2]
    bindings = packet["observed_selected_wiki_links"]
    assert len(bindings) == 1
    assert bindings[0]["observed_label"] == "river wardens"
    assert all(item["referenced_evidence_id"] == eid for item in bindings)
    assert all(item["accepted_destination"] == page.landmarks[0].wiki_url for item in bindings)
    assert all(item["selection_paths"] == ["/landmarks/0/wiki_url"] for item in bindings)
    assert all(item["original_origins"][0]["raw_sha256"] in library._captures[item["document_id"]].raw_object_refs
               for item in bindings)
    assert all(item["captured_block_range"]["start"] is not None for item in bindings)
    assert packet["source_records"] == before["source_records"] and basis.source_packet == before
    assert _offered(packet) == _offered({key: value for key, value in packet.items() if key != "observed_selected_wiki_links"})
    assert all("observed_selected_wiki_links" not in call[2] for call in run.calls[1:])


def test_one_witness_keeps_all_selection_paths_and_distinct_exact_uris(tmp_path):
    library, units = sources(tmp_path, extra_html=(
        "<p><a href='/wiki/River_wardens'>Another alias</a> repeats the destination.</p>"))
    page = selected_page()
    page.landmarks = page.landmarks[:1]
    for index, url in enumerate([
        page.landmarks[0].wiki_url,
        "https://warcraft.wiki.gg/wiki/Watcher_(east)",
        "https://warcraft.wiki.gg/wiki/Watcher_(west)",
        "https://warcraft.wiki.gg/wiki/River%5Fwardens",
    ], start=1):
        page.landmarks.append(page.landmarks[0].model_copy(update={
            "id": f"landmark-witness-{index}", "wiki_url": url}))
    selection = selection_from_page(page)
    packet = packet_for(units)
    before = deepcopy(packet)
    bindings = _selected_wiki_link_bindings(selection, library, packet)
    assert bindings == _selected_wiki_link_bindings(selection, library, packet)
    assert [item["accepted_destination"] for item in bindings] == [
        page.landmarks[0].wiki_url,
        "https://warcraft.wiki.gg/wiki/River%5Fwardens",
        "https://warcraft.wiki.gg/wiki/Watcher_(east)",
        "https://warcraft.wiki.gg/wiki/Watcher_(west)",
    ]
    assert bindings[0]["selection_paths"] == ["/landmarks/0/wiki_url", "/landmarks/1/wiki_url"]
    assert bindings[0]["observed_label"] == "river wardens"
    assert bindings[1]["selection_paths"] == ["/landmarks/4/wiki_url"]
    assert bindings[1]["referenced_evidence_id"] == bindings[0]["referenced_evidence_id"]
    assert bindings[2]["observed_label"] == bindings[3]["observed_label"] == "Watcher"
    assert bindings[2]["selection_paths"] == ["/landmarks/2/wiki_url"]
    assert bindings[3]["selection_paths"] == ["/landmarks/3/wiki_url"]
    assert packet == before


def test_unoffered_original_cannot_supply_a_destination_witness(tmp_path):
    library, units = sources(tmp_path)
    packet = packet_for(units[1:])  # Only the omitted first original links to this destination.
    assert _selected_wiki_link_bindings(selection_from_page(selected_page()), library, packet) == []


def test_literal_original_target_survives_plain_text_wire_and_encoded_destination(tmp_path):
    library, _, _, units = literal_source(tmp_path, "The district includes [[Founder's Tower]].")
    page = selected_page("https://warcraft.wiki.gg/wiki/Founder%27s_Tower")
    selection = selection_from_page(page)
    packet = packet_for(units)
    assert "[[Founder's Tower]]" not in units[0]["text"]
    bindings = _selected_wiki_link_bindings(selection, library, packet)
    assert len(bindings) == 1
    binding = bindings[0]
    assert binding["referenced_evidence_id"] == units[0]["evidence_id"]
    assert binding["observed_label"] == binding["observed_target"] == "Founder's Tower"
    assert binding["accepted_destination"] == page.landmarks[0].wiki_url
    origin = binding["original_origins"][0]
    assert origin["start"] is not None and origin["stop"] > origin["start"]


@pytest.mark.parametrize("fault", ["original-mismatch", "delivered-mismatch", "raw-mismatch", "context-only"])
def test_changed_or_nonoriginal_proof_cannot_supply_a_selected_link_binding(tmp_path, fault):
    library, units = sources(tmp_path)
    eid = units[0]["evidence_id"]
    packet = packet_for(units[:1])
    if fault == "original-mismatch":
        library._records[eid]["text"] += " Changed original."
    elif fault == "delivered-mismatch":
        changed = deepcopy(units[0])
        changed["text"] += " Changed delivery."
        packet = packet_for([changed])
    elif fault == "raw-mismatch":
        capture = library._captures[units[0]["document_id"]]
        library.store._path("raw", capture.raw_object_refs[0], ".bin").write_bytes(b"Changed raw original")
    else:
        library._records[eid]["pointer"] = None
        library._records[eid]["pointer_status"] = "context_only"
    assert _selected_wiki_link_bindings(selection_from_page(selected_page()), library, packet) == []
