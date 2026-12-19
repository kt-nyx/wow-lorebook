"""Explicit publication intent changes no character facts or source truth."""
from copy import deepcopy
from dataclasses import replace

import pytest
from pydantic import ValidationError
from test_guide_cast import check, published, setup
from test_guide_entries import basis_for, entries_for

from pipeline.contracts.guide_v2 import LoreReference
from pipeline.research.guide_cast import (
    CastPublicLinkIntentDecision,
    apply_cast_public_link_intent,
    cast_public_link_intent_context,
    finalize_cast_research,
)
from pipeline.research.guide_correction_contracts import CastPublicLinkIntentScope
from pipeline.research.guide_inventory import packet_withheld_public_link_keys
from pipeline.research.guide_workflow import guide_writer_packet, public_lore_targets
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest


def fixture(tmp_path):
    payload, options = setup(tmp_path, count=1)
    payload.source_gaps = ["The exact public article may expose a later office; an unlinked portrait satisfies this limitation.", "An unrelated factual gap remains."]
    cast = finalize_cast_research(payload, **options)
    metadata = PageMetadata("instance-citadel", "instance", "Observed Citadel", "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley")
    basis = basis_for(options["library"], metadata, depiction="opening", representation="retail-citadel")
    entries = replace(entries_for(basis, cast=cast), gaps=tuple(cast.gaps))
    actor = cast.actors[0]
    scope = CastPublicLinkIntentScope(kind="cast_public_link_intent", actor_id=actor.id,
        candidate_sha256=digest(actor.proposal.candidate.model_dump(mode="json")),cast_sha256=digest(cast.model_dump(mode="json")),
        withheld_wiki_url="https://warcraft.wiki.gg/wiki/Observed_Citadel", evidence_ids=tuple(actor.proposal.candidate.identity_evidence_ids),
        prior_cast_gap=cast.gaps[0], prior_cast_gap_sha256=digest(cast.gaps[0]))
    context = cast_public_link_intent_context(entries, scope, library=options["library"])
    decision = CastPublicLinkIntentDecision(context_sha256=digest(context), disposition="withhold",
        evidence_ids=list(scope.evidence_ids), reason="Only the explicit publication capability was missing; the unchanged guardian stays visible.")
    return entries, scope, decision, options


def test_marker_overlay_preserves_actor_and_other_source_obligations(tmp_path):
    before, scope, decision, options = fixture(tmp_path)
    after = apply_cast_public_link_intent(before, scope, decision, library=options["library"], delivered_evidence_ids=options["offered_evidence_ids"])
    assert after.cast.gaps == before.cast.gaps[1:]
    assert after.cast.inventory.unresolved_questions == before.cast.inventory.unresolved_questions[1:]
    assert after.gaps == before.gaps[1:]
    actor = deepcopy(after.cast.actors[0])
    actor.proposal.candidate.metadata.pop()
    assert actor == before.cast.actors[0]
    assert after.cast.rows == before.cast.rows
    assert after.cast.pending_rank_coverage == before.cast.pending_rank_coverage
    assert after.source_questions == before.source_questions
    packet = {"writer_context":{"characters":[{"candidate": after.cast.actors[0].proposal.candidate.model_dump(mode="json")}]}}
    assert packet_withheld_public_link_keys(packet,library=options["library"],offered_evidence_ids=options["offered_evidence_ids"])
    packet["source_records"] = [options["library"].record(eid) for eid in options["offered_evidence_ids"]]
    assert not public_lore_targets(options["library"],packet)
    offered, targets = guide_writer_packet(packet,library=options["library"],original_sources={})
    assert not targets and not offered["approved_lore_targets"]
    assert scope.withheld_wiki_url in str(offered)  # Private marker/proof remains available.
    page, proofs = published(after.cast)
    for view in ("default", "revealed"):
        getattr(page.characters[0],view).wiki_url=scope.withheld_wiki_url
    result=check(page,after.cast,proofs,options)
    assert any("explicitly withheld" in gap for gap in result.gaps)
    page.characters[0].default.wiki_url=None
    page.characters[0].revealed.wiki_url=None
    page.references=[LoreReference(id="withheld",wiki_url=scope.withheld_wiki_url)]
    assert any("reintroduces" in gap for gap in check(page,after.cast,proofs,options).gaps)


@pytest.mark.parametrize("defect",["uri", "actor", "source", "fact"])
def test_marker_scope_refuses_changed_actor_source_or_uri(tmp_path,defect):
    before,scope,decision,options=fixture(tmp_path)
    if defect=="uri":
        scope=scope.model_copy(update={"withheld_wiki_url":"https://example.com/unobserved"})
    elif defect=="actor":
        scope=scope.model_copy(update={"actor_id":"another-actor"})
    elif defect=="source":
        scope=scope.model_copy(update={"evidence_ids":("unread",)})
    else:
        before.cast.actors[0].proposal.candidate.local_relation="Changed actor fact"
    with pytest.raises((ValueError,ValidationError)):
        apply_cast_public_link_intent(before,scope,decision,library=options["library"],delivered_evidence_ids=options["offered_evidence_ids"])


def test_link_repair_cannot_reintroduce_withheld_uri_from_old_catalog(tmp_path):
    from test_guide_authoring import bound_example

    from pipeline.research.guide_authoring import bind_author_prose, finalize_bound_links

    old,library,units,selection,plan=bound_example(tmp_path)
    uri=old.lore_targets[0].wiki_url
    candidate={"observed_name":"river wardens","identity_evidence_ids":[units[0]["evidence_id"]],
        "metadata":[dict(field="withheld-public-wiki-url-v1",value=uri,evidence_ids=[units[0]["evidence_id"]])]}
    bound=bind_author_prose(old.draft,prepared_plan=plan,selection=selection,library=library,
        offered_evidence_ids=old.offered_evidence_ids,lore_targets=old.lore_targets,
        source_packet={"source_records":units,"public_link_candidates":[candidate]})
    occurrence=bound.draft.lore_links[0].model_copy(update={"context_text":None})
    with pytest.raises(ValueError,match="explicitly withheld"):
        finalize_bound_links(bound,[occurrence],library=library)
