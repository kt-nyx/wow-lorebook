"""Existing literal aliases can preserve encounter coverage without a retrospective public label."""
from types import SimpleNamespace

from test_guide_cast import setup

from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_inventory import finalize_inventory
from pipeline.research.guide_models import GuideResearchPayload


def identity(actor, options):
    return finalize_inventory(GuideResearchPayload(brief=options["brief"], candidates=[actor.proposal.candidate], coverage=[]),
        library=options["library"], subject_page_id=options["instance_id"], depiction_key=options["depiction_key"],
        offered_evidence_ids=options["offered_evidence_ids"], offered_documents=options["offered_documents"],
        applicable_representation_refs=options["applicable_representation_refs"]).candidates[0]


def test_attested_opening_name_keeps_private_encounter_alias_and_no_unobserved_url(tmp_path):
    payload, options = setup(tmp_path, count=2,
        first_presence="Guard 1, also called the Ashen Sentinel, is a current guardian in Observed Citadel. Guard 1 is an ally to both Alliance and Horde.")
    payload.rows[0].observed_name = "Ashen Sentinel"
    payload.actors[0].aliases = ["Ashen Sentinel"]
    payload.actors[0].candidate.wiki_url = None
    cast = finalize_cast_research(payload, **options)
    actor = next(actor for actor in cast.actors if actor.proposal.candidate.key == "guard-1")
    assert actor.proposal.candidate.observed_name == "Guard 1"
    assert actor.proposal.aliases == ["Ashen Sentinel"]
    assert next(row for row in cast.rows if row.proposal.key == "row-1").actor_ids == [actor.id]
    assert next(row for row in cast.inventory.actors if row.id == actor.id).inclusion == "required"
    assert actor.proposal.candidate.wiki_url is None
    assert identity(actor, options).observed_wiki_url is None
    assert not cast.gaps


def test_null_candidate_url_does_not_suppress_a_uniquely_observed_destination(tmp_path):
    payload, options = setup(tmp_path, count=2,
        first_presence='Guard 1, also called the Ashen Sentinel, is a current guardian in Observed Citadel. <a href="https://warcraft.wiki.gg/wiki/Ashen_Sentinel">Guard 1</a> is an ally to both Alliance and Horde.')
    payload.rows[0].observed_name = "Ashen Sentinel"
    payload.actors[0].aliases = ["Ashen Sentinel"]
    payload.actors[0].candidate.wiki_url = None
    # Exercise identity qualification itself: HTML inline links add separate
    # source blocks, so this fixture's ordinary cast-row enumeration is irrelevant.
    payload.actors[0].candidate.identity_evidence_ids = sorted(options["library"]._records)
    actor = SimpleNamespace(proposal=payload.actors[0])
    assert identity(actor, options).observed_wiki_url == "https://warcraft.wiki.gg/wiki/Ashen_Sentinel"
