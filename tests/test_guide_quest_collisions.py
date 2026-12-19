"""Conflicting original ID claims remain separate sources, not duplicate invitations."""

from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline.research.captures import SourceIdentity
from pipeline.research.guide_maps import MapResolution
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    selected_offer_variant,
    story_family_id,
    story_invitations,
    validate_story_decisions,
)
from pipeline.research.models import Question, validate_reference_keys
from pipeline.research.normalization import normalize_wikitext
from tests.test_guide_external_identity import GIVER, QUEST, TITLE, anchor, inspect, read, session
from tests.test_guide_stories import payload_for, quest_library


def conflicting_sources(tmp_path):
    return quest_library(tmp_path, [dict(id=710, title="Archive Appeal", name="Archive Appeal", side="Both",
        start="[[Lantern Guide]]", previous="None"), dict(id=710, title="Garden Appeal", name="Garden Appeal",
        side="Both", start="[[Garden Warden]]", previous="None")])


def test_conflicting_complete_names_and_givers_keep_all_originals_and_deterministic_source_keys(tmp_path):
    library, offered = conflicting_sources(tmp_path)
    before = deepcopy(library._records)
    quests = observe_quests(library, offered)
    assert [quest.model_dump() for quest in quests] == [quest.model_dump() for quest in observe_quests(library, offered[::-1])]
    assert len({quest.key for quest in quests}) == 2
    assert all(quest.key.startswith("quest-710-source-") and quest.quest_id == 710 for quest in quests)
    assert {quest.title for quest in quests} == {"Archive Appeal", "Garden Appeal"}
    assert {quest.giver_text.strip() for quest in quests} == {"[[Lantern Guide]]", "[[Garden Warden]]"}
    assert all(quest.observed_quest_ids == [710] and any(issue.code == "identity" for issue in quest.entry_issues)
               for quest in quests)
    assert set().union(*(set(quest.evidence_ids) for quest in quests)) == set(offered)
    assert all(set(offered).issubset(issue.evidence_ids) for quest in quests for issue in quest.entry_issues)
    assert library._records == before
    story = StoryDecisionPayload.model_validate(payload_for(quests))
    with pytest.raises(ValueError, match="unresolved original"):
        validate_story_decisions(story, quests=quests, library=library, offered_evidence_ids=offered)


def test_identical_source_rereads_keep_ordinary_key_without_inventing_a_conflict(tmp_path):
    library, offered = quest_library(tmp_path, [dict(id=710, title="Archive Appeal", side="Both", previous="None")])
    quest, = observe_quests(library, offered + offered)
    assert quest.key == "quest-710" and not quest.entry_issues
    assert quest.model_dump() == observe_quests(library, offered)[0].model_dump()


def test_later_collision_preserves_prior_source_question_and_group_keys_but_gates_both_sources(tmp_path):
    library, offered = conflicting_sources(tmp_path)
    first_doc = next(doc for doc, header in library.documents.items() if header["name"] == "Archive Appeal")
    first_ids = [eid for eid in offered if library.record(eid)["document_id"] == first_doc]
    prior = observe_quests(library, first_ids)
    question = Question(key="entry-identity", question="Which original identifies the current entry?",
        affected_keys=[prior[0].key], material=True, status="open", evidence_ids=first_ids,
        next_discriminating_source_or_null="The current offer original", resolution_or_null=None)
    original_group = payload_for(prior)
    grown = observe_quests(library, offered, prior_quests=prior)
    current = next(quest for quest in grown if quest.document_id == first_doc)
    assert current.key == prior[0].key == "quest-710"
    assert current.key == original_group["groups"][0]["identity_anchor_quest_key"]
    assert all(any(issue.code == "identity" for issue in quest.entry_issues) for quest in grown)
    validate_reference_keys(question, {quest.key for quest in grown})
    assert [quest.model_dump() for quest in grown] == [quest.model_dump() for quest in
        observe_quests(library, offered[::-1], prior_quests=grown)]


@pytest.mark.parametrize("fault", ["document", "key", "missing-source"])
def test_prior_binding_cannot_repeat_or_drop_a_source(tmp_path, fault):
    library, offered = conflicting_sources(tmp_path)
    prior = observe_quests(library, offered)
    if fault == "document":
        prior.append(prior[0].model_copy(update={"key": "other-key"}))
    elif fault == "key":
        prior[1].key = prior[0].key
    else:
        offered = [eid for eid in offered if library.record(eid)["document_id"] != prior[0].document_id]
    with pytest.raises(ValueError, match="repeat|missing"):
        observe_quests(library, offered, prior_quests=prior)


def test_changed_original_is_not_normalized_into_a_collision_choice(tmp_path):
    library, offered = conflicting_sources(tmp_path)
    library._records[offered[0]]["text"] = "A changed value cannot replace the original."
    with pytest.raises(ValueError, match="exact retained original"):
        observe_quests(library, offered)


def test_prior_identity_proof_cannot_disappear_while_its_document_remains(tmp_path):
    library, offered = conflicting_sources(tmp_path)
    prior = observe_quests(library, offered)
    omitted = prior[0].field_evidence["id"][0]
    reduced = set(offered) - {omitted}
    assert any(library.record(eid)["document_id"] == prior[0].document_id for eid in reduced)
    with pytest.raises(ValueError, match="missing prior original evidence"):
        observe_quests(library, reduced, prior_quests=prior)


def test_new_complete_original_can_answer_uncertainty_without_dropping_the_prior_proof(tmp_path):
    library, offered = quest_library(tmp_path, [dict(id=710, title="Archive Appeal", side="Both", previous="None")])
    whole = next(eid for eid in offered if library.record(eid)["field_name"] == "id")
    original = library.record(whole)
    partial = library.read(original["document_id"], selection="field:" + original["field_id"], max_chars=1)["units"][0]["evidence_id"]
    first_pool = (set(offered) - {whole}) | {partial}
    prior = observe_quests(library, first_pool)
    assert any(issue.code == "partial" for issue in prior[0].entry_issues)
    continued, = observe_quests(library, first_pool | {whole}, prior_quests=prior)
    assert continued.key == prior[0].key and continued.quest_id == 710
    assert partial in continued.evidence_ids and whole in continued.evidence_ids
    assert not any(issue.code == "partial" for issue in continued.entry_issues)


def offer_sources(tmp_path, *, same_offer=False, discord=False):
    active, docs, calls = session(tmp_path, original_id="|id=73102" if discord else f"|id={QUEST}")
    if not discord:
        name = TITLE if same_offer else "Garden Appeal"
        giver = GIVER if same_offer else "Garden Warden"
        body = f"{{{{Questbox|id={QUEST}|name={name}|start=[[{giver}]]|side=Both|previous=None|description=The garden's opening appeal.}}}}"
        capture = normalize_wikitext(body, identity=SourceIdentity(wiki_id="warcraft-en", page_id=99, revision_id=17,
            canonical_title="Garden Appeal", canonical_url="https://warcraft.wiki.gg/wiki/Garden_Appeal"),
            raw_object_hash=active.store.put_raw(body.encode()))
        active.store.put_capture(capture)
        active._extend(active.view.model_copy(update={"capture_digests": (*active.view.capture_digests, capture.digest)}))
    args, offered = anchor(active, docs[TITLE])
    if not discord:
        args["quest_evidence_id"] = read(active, docs[TITLE], group="Questbox", name="id")[0]["evidence_id"]
        offered.add(args["quest_evidence_id"])
    for doc, capture in list(active.library._captures.items()):
        for field in capture.fields:
            if field.group.casefold() == "questbox" and field.text:
                offered.update(row["evidence_id"] for row in active.library.read(doc, selection="field:" + field.id)["units"])
    result = inspect(active, args, offered)
    assert result["status"] == "accepted", result
    delivered = offered | {row["evidence_id"] for row in result["units"]}
    variants = active.quest_offer_variants(delivered)
    if same_offer:
        other = next(doc for doc, header in active.library.documents.items() if header["name"] == "Garden Appeal")
        other_args = dict(document_id=other, quest_id=QUEST, giver_name=GIVER)
        for name, key in [("id", "quest_evidence_id"), ("name", "quest_name_evidence_id"), ("start", "giver_evidence_id")]:
            other_args[key] = read(active, other, group="Questbox", name=name)[0]["evidence_id"]
            delivered.add(other_args[key])
        other_result = active.execute("inspect_quest_offer_variant", other_args, operation_id="other-offer",
            role="zone-test-research", documents={other}, references=set(delivered), offered_evidence_ids=delivered)
        assert other_result["status"] == "accepted", other_result
        delivered |= {row["evidence_id"] for row in other_result["units"]}
        variants = active.quest_offer_variants(delivered)
    return active, args, delivered, variants, calls


def selected_story(quests, variant):
    chosen = next(quest for quest in quests if quest.document_id == variant.document_id)
    body = payload_for(quests, members=[chosen.key])
    entry = body["groups"][0]["entries"][0]
    entry.update(offer_variant_id=variant.id, giver_name=variant.giver_name, faction=variant.faction,
        principal_evidence_ids=variant.evidence_ids, safe_surface_evidence_ids=variant.evidence_ids)
    return StoryDecisionPayload.model_validate(body), chosen


def test_exact_offer_qualifies_only_its_bound_source_without_resolving_the_other_claim(tmp_path):
    active, _args, offered, variants, _calls = offer_sources(tmp_path)
    try:
        quests = observe_quests(active.library, offered, offer_variants=variants)
        story, chosen = selected_story(quests, variants[0])
        before = [quest.model_dump() for quest in quests]
        validate_story_decisions(story, quests=quests, library=active.library, offered_evidence_ids=offered)
        assert [quest.model_dump() for quest in quests] == before
        other = next(quest for quest in quests if quest.document_id != chosen.document_id)
        assert other.entry_gaps and not other.offer_variants
        wrong = story.groups[0].entries[0].model_copy(update={"quest_key": other.key})
        with pytest.raises(ValueError, match="no unique qualified"):
            selected_offer_variant(other, wrong)
        other.offer_variants = variants
        with pytest.raises(ValueError, match="another observed source"):
            selected_offer_variant(other, wrong)
        missing = offered - {variants[0].anchor_arguments["quest_evidence_id"]}
        with pytest.raises(ValueError, match="dependencies delivered"):
            validate_story_decisions(story, quests=quests, library=active.library, offered_evidence_ids=missing)
    finally:
        active.close()


@pytest.mark.parametrize("unresolved", [False, True])
def test_known_external_id_disagreement_blocks_ordinary_entry_without_cross_document_collision(tmp_path, unresolved):
    active, _args, offered, variants, _calls = offer_sources(tmp_path, discord=True)
    try:
        if unresolved:
            variants = [variant.model_copy(update={"status": "unresolved", "issues": ["Giver needs further proof"]})
                        for variant in variants]
        quest, = observe_quests(active.library, offered, offer_variants=variants)
        assert quest.quest_id == 73102 and quest.observed_quest_ids == [73102]
        assert any("external offer identity" in issue.reason for issue in quest.entry_issues)
        ordinary = StoryDecisionPayload.model_validate(payload_for([quest]))
        with pytest.raises(ValueError, match="unresolved original"):
            validate_story_decisions(ordinary, quests=[quest], library=active.library, offered_evidence_ids=offered)
        if not unresolved:
            story, _ = selected_story([quest], variants[0])
            validate_story_decisions(story, quests=[quest], library=active.library, offered_evidence_ids=offered)
            assert quest.quest_id == 73102 and quest.entry_issues
    finally:
        active.close()


@pytest.mark.parametrize("omission", ["provider-proof", "candidate"])
def test_prior_external_discord_cannot_clear_by_omitting_provider_proof_or_candidate(tmp_path, omission):
    active, _args, offered, variants, _calls = offer_sources(tmp_path, discord=True)
    try:
        prior = observe_quests(active.library, offered, offer_variants=variants)
        assert any("external offer identity" in issue.reason for issue in prior[0].entry_issues)
        if omission == "provider-proof":
            proof = next(eid for eid in variants[0].evidence_ids
                         if active.library.record(eid).get("field_id") == "quest:description")
            with pytest.raises(ValueError, match="missing prior original evidence"):
                observe_quests(active.library, offered - {proof}, offer_variants=variants, prior_quests=prior)
        else:
            with pytest.raises(ValueError, match="prior offer binding"):
                observe_quests(active.library, offered, offer_variants=[], prior_quests=prior)
    finally:
        active.close()


def test_two_source_keys_cannot_duplicate_the_same_verified_offer_but_faction_variants_survive(tmp_path):
    active, _args, offered, variants, _calls = offer_sources(tmp_path, same_offer=True)
    try:
        quests = observe_quests(active.library, offered, offer_variants=variants)
        body = payload_for(quests)
        group = body["groups"][0]
        group["entries"] = []
        for quest in quests:
            variant = quest.offer_variants[0]
            group["entries"].append(dict(route_key=quest.key, quest_key=quest.key, kind="principal", faction="shared",
                offer_variant_id=variant.id, giver_name=GIVER, principal_evidence_ids=variant.evidence_ids,
                safe_surface_evidence_ids=variant.evidence_ids, title="An Archive Appeal", call_to_action="Help preserve the archive.",
                reason="A qualified current offer."))
        with pytest.raises(ValueError, match="Duplicate principal"):
            validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=quests,
                library=active.library, offered_evidence_ids=offered)
        for faction in ["alliance", "horde"]:
            group["entries"][1].update(faction=faction, faction_evidence_ids=quests[0].faction_evidence_ids)
            with pytest.raises(ValueError, match="overlapping audience"):
                validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=quests,
                    library=active.library, offered_evidence_ids=offered)
        for entry, faction in zip(group["entries"], ["alliance", "horde"], strict=True):
            entry.update(faction=faction, faction_evidence_ids=quests[0].faction_evidence_ids)
        validate_story_decisions(StoryDecisionPayload.model_validate(body), quests=quests,
            library=active.library, offered_evidence_ids=offered)
    finally:
        active.close()


@pytest.mark.parametrize("second_faction", ["shared", "alliance", "horde"])
def test_duplicate_physical_offer_produces_a_gap_without_choosing_either_source(tmp_path, second_faction):
    library, offered = conflicting_sources(tmp_path)
    quests = observe_quests(library, offered)
    body = payload_for(quests)
    group = body["groups"][0]
    entry = group["entries"][0]
    group["entries"] = [dict(entry, route_key=quest.key, quest_key=quest.key) for quest in quests]
    group["entries"][1]["faction"] = second_faction
    maps = {}
    for quest, faction in zip(quests, ["shared", second_faction], strict=True):
        maps[story_family_id("zone-glen", quests[0]) + "-" + quest.key] = MapResolution(status="resolved",
            target=dict(destination_id="label-" + quest.key, ui_map_id=22, x=.35, y=.62,
                quest_id=710), gaps=[], catalog_build="fixture", catalog_sha256="fixture",
            evidence_ids=offered, faction=faction, giver_name=None, entry_document_id=quest.document_id,
            entry_wiki_url=quest.wiki_url)
    invitations, gaps = story_invitations(StoryDecisionPayload.model_validate(body), zone_id="zone-glen", quests=quests, maps=maps)
    assert not invitations and any("Duplicate verified" in gap for gap in gaps)
