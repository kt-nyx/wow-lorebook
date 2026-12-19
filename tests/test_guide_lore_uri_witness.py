"""Current URI spelling comparisons preserve literal source and target bytes."""
from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline.addon.guide_v2 import validate_guide
from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    LoreLinkOccurrence,
    _lore_label_witnesses,
    _same_observed_wiki_destination,
    compile_lore_links,
)
from pipeline.research.normalization import normalize_wikitext

PREFIX = "https://warcraft.wiki.gg/wiki/"


@pytest.mark.parametrize("observed,target", [
    ("Settler's_Hall_(old)", "Settler%27s_Hall_%28old%29"),
    ("Settler%27s_Hall_%28old%29", "Settler's_Hall_(old)"),
    ("Name%2C_Inc.", "Name,_Inc."),
    ("Book%3AChapter/Part", "Book:Chapter/Part"),
    ("100%25", "100%25"),
    ("%C3%89owyn", "Éowyn"),
    ("Title_(old)#Exact%20anchor", "Title_%28old%29#Exact%20anchor"),
])
def test_transport_spellings_of_same_wiki_title_compare_without_rewriting(observed, target):
    assert _same_observed_wiki_destination(PREFIX + observed, PREFIX + target)


@pytest.mark.parametrize("observed,target", [
    (PREFIX + "Title_(old)", PREFIX + "title_%28old%29"),
    (PREFIX + "Title", "https://wowpedia.fandom.com/wiki/Title"),
    (PREFIX + "Title", "http://warcraft.wiki.gg/wiki/Title"),
    (PREFIX + "Title", "https://warcraft.wiki.gg.evil.example/wiki/Title"),
    (PREFIX + "Title?oldid=7", PREFIX + "Title"),
    (PREFIX + "Title?", PREFIX + "Title"),
    (PREFIX + "Title?oldid=7", PREFIX + "Title?oldid=7"),
    (PREFIX + "Title#First", PREFIX + "Title#Second"),
    (PREFIX + "Title#A%20B", PREFIX + "Title#A_B"),
    (PREFIX + "Title#%41", PREFIX + "Title#A"),
    (PREFIX + "Title#", PREFIX + "Title"),
    (PREFIX + "Title_%2528old%2529", PREFIX + "Title_(old)"),
    (PREFIX + "Title_%2528old%2529", PREFIX + "Title_%28old%29"),
    (PREFIX + "%FF", PREFIX + "%FE"),
    (PREFIX + "%FF", PREFIX + "%FF"),
    (PREFIX + "Title#%FF", PREFIX + "Title#%FE"),
    (PREFIX + "100%", PREFIX + "100%25"),
    (PREFIX + "100%ZZ", PREFIX + "100%25ZZ"),
])
def test_transport_comparison_never_borrows_other_identity_scope_or_decoding(observed, target):
    assert not _same_observed_wiki_destination(observed, target)


@pytest.mark.parametrize("destination", ["Settler's_Hall_(old)", "Settler%27s_Hall_%28old%29"])
def test_actual_original_witness_compiles_both_preserved_uri_spellings(tmp_path, destination):
    store = CaptureStore(tmp_path / "objects")
    text = "The [[Settler's Hall (old)|Settler's Hall]] holds the records."
    capture = normalize_wikitext(text, identity=SourceIdentity(wiki_id="warcraft-en", page_id=1, revision_id=2,
        canonical_title="Observed place", canonical_url=PREFIX + "Observed_place"), raw_object_hash=store.put_raw(text.encode()))
    store.put_capture(capture)
    library = CaptureLibrary(store, SourceView(capture_digests=(capture.digest,)))
    document = next(iter(library.documents))
    evidence = library.read(document, max_chars=6000)["units"][0]["evidence_id"]
    original_capture, original_records = capture.model_dump_json(), deepcopy(library._records)
    target = ApprovedLoreTarget(id="observed-hall", wiki_url=PREFIX + destination, labels=["Settler's Hall"], evidence_ids=[evidence])
    page = validate_guide(dict(schema_version="zone_guide.v2", zone_id="zone-observed", name="Observed place",
        wiki_url=PREFIX + "Observed_place", at_a_glance={"text": "Settler's Hall holds the records."},
        currently={"text": "The records remain in the hall."}, landmarks=[], story_invitations=[],
        history_sections=[dict(id="records", heading="The Records", body={"text": "The hall keeps the records."})]))
    occurrence = LoreLinkOccurrence(field_path="/at_a_glance/text", exact_phrase="Settler's Hall", target_id=target.id)
    target_before, proposal_before = target.model_dump_json(), occurrence.model_dump_json()
    witnesses = _lore_label_witnesses([target], library=library, offered_evidence_ids=[evidence])
    assert witnesses[target.id]["settler's hall"] == [evidence]
    compiled = compile_lore_links(page, [occurrence], targets=[target], library=library, offered_evidence_ids=[evidence])
    assert compiled.references[0].wiki_url == PREFIX + destination
    assert target.model_dump_json() == target_before and occurrence.model_dump_json() == proposal_before
    assert capture.model_dump_json() == original_capture and library._records == original_records
