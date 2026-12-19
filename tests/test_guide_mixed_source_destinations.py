"""Retained provider originals do not become approved Wiki destinations."""

from dataclasses import replace
from hashlib import sha256

import pytest
from pydantic import ValidationError
from test_guide_entries import basis_for, entries_for
from test_guide_inventory import candidate, containing, finish
from test_guide_quest_offer_capture import offer_page

from pipeline.research.capture_library import CaptureBinding, CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_entries import resolve_child_metadata
from pipeline.research.guide_inventory import CandidateValidationError
from pipeline.research.guide_quest_offer_capture import parse_wowhead_quest_offer
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.projection import PageMetadata

WIKI_URL = "https://warcraft.wiki.gg/wiki/The_Library"
PROVIDER_URL = "https://www.wowhead.com/quest=901/opening-call"


def mixed_library(tmp_path, *, child_type="Dungeon"):
    store = CaptureStore(tmp_path / "objects")
    captures = []
    bindings = {}
    for page_id, title, text in [
        (1, "The Citadel", "[[The Library]] is an archive beneath the citadel."),
        (2, "The Library", "{{Infobox instance|name=The Library|type=" + child_type + "}}"),
    ]:
        capture = normalize_wikitext(text, identity=SourceIdentity(
            wiki_id="warcraft-en", page_id=page_id, revision_id=10 + page_id,
            canonical_title=title, canonical_url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            raw_object_hash=store.put_raw(text.encode()))
        store.put_capture(capture)
        captures.append(capture.digest)
        if page_id == 1:
            bindings[capture.digest] = CaptureBinding(
                project_page_id="zone-citadel", entity_type="zone", source_role="primary")
    raw = offer_page(quest_id=901, quest_name="The Library", giver_name="Archivist One",
        description="The Library is a dungeon beneath the citadel.").replace(
            b"/scourge-first-alliance-later", b"/opening-call")
    provider = parse_wowhead_quest_offer(raw, source_url=PROVIDER_URL,
        expected_sha256=sha256(raw).hexdigest(), quest_id=901,
        expected_quest_name="The Library", observed_utc="2026-11-21T00:00:00Z")
    store.put_raw(raw)
    store.put_capture(provider.capture)
    captures.append(provider.capture.digest)
    library = CaptureLibrary(store, SourceView(capture_digests=tuple(captures)), bindings=bindings)
    reads = {}
    for doc in library.documents:
        units = library.read(doc, max_chars=30000)["units"]
        for field in library._captures[doc].fields:
            units.extend(library.read(doc, selection="field:" + field.id, max_chars=30000)["units"])
        reads.update((unit["text"], unit) for unit in units)
    metadata = PageMetadata("zone-citadel", "zone", "The Citadel", "https://warcraft.wiki.gg/wiki/The_Citadel")
    child = PageMetadata("instance-library", "instance", "The Library", WIKI_URL, parent_zone_id=metadata.id)
    return library, reads, metadata, child


def test_provider_originals_do_not_interrupt_exact_child_classification(tmp_path):
    library, _, metadata, child = mixed_library(tmp_path)
    result = resolve_child_metadata([child], entries=entries_for(basis_for(library, metadata)), library=library)
    assert result.child_guides[0].instance_type == "dungeon"
    assert not result.gaps and result.evidence_ids
    assert all(library.documents[library.record(eid)["document_id"]]["url"] == WIKI_URL
               for eid in result.evidence_ids)


def test_matching_provider_name_does_not_own_child_article_or_supply_its_type(tmp_path):
    library, reads, metadata, child = mixed_library(tmp_path, child_type="Academy")
    provider_eid = containing(reads, "The Library is a dungeon")["evidence_id"]
    proposal = candidate(reads, "is an archive", name="The Library", kind="instance",
        metadata=[dict(field="instance-type", value="dungeon", evidence_ids=[provider_eid])])
    basis = basis_for(library, metadata, candidates=[proposal], depiction="current-frame", representation="selected-retail")
    result = resolve_child_metadata([child], entries=replace(entries_for(basis), candidate_inventory=basis.inventory), library=library)
    assert result.child_guides[0].instance_type is None
    assert any("not established by its original classification" in gap for gap in result.gaps)


def test_provider_name_header_is_ignored_while_observed_wiki_link_is_retained(tmp_path):
    library, reads, _, _ = mixed_library(tmp_path)
    provider_eid = containing(reads, "The Library is a dungeon")["evidence_id"]
    wiki_eid = containing(reads, "is an archive")["evidence_id"]
    proposal = candidate(reads, "is an archive", name="The Library", kind="instance",
        identity_evidence_ids=[provider_eid, wiki_eid], wiki_url=WIKI_URL)
    result = finish(library, [proposal], subject="zone-citadel").candidates[0]
    assert result.observed_wiki_url == WIKI_URL
    assert provider_eid in result.proposal.identity_evidence_ids
    with pytest.raises(CandidateValidationError, match="Wiki destination was not observed"):
        finish(library, [proposal.model_copy(update={"identity_evidence_ids": [provider_eid]})], subject="zone-citadel")
    with pytest.raises(ValidationError, match="wiki_url"):
        finish(library, [proposal.model_copy(update={"wiki_url": PROVIDER_URL})], subject="zone-citadel")
