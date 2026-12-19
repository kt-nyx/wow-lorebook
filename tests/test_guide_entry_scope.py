"""One exact unknown readiness rule cannot become a changed story or answer."""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_guide_quest_offers import inspect, retained_session

from pipeline.research.captures import SourceIdentity
from pipeline.research.guide_entry_scope import (
    CLAIM_ASPECTS,
    ENTRY_SCOPE_OWNERS,
    EntryClaimScopeDecision,
    EntryClaimScopeReview,
    entry_claim_scope_inputs,
    validate_entry_claim_scope,
    validate_entry_claim_scope_review,
)
from pipeline.research.guide_stories import StoryGroup, StoryOmission, observe_quests
from pipeline.research.models import BoundaryCheckPayload, Question
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.runtime import digest


@pytest.fixture
def scope(tmp_path):
    calls = []
    active, args, offered, _ = retained_session(tmp_path, calls, previous="[[Harvest Work]], [[Tool Work]]")
    result = inspect(active, args, offered)
    delivered = set(offered) | {row["evidence_id"] for row in result["units"]}
    added = []
    for index, (title, account) in enumerate((
        ("Harvest Work", "The crops need tending before winter."),
        ("Tool Work", "The farm's tools have been stolen."),
    )):
        raw = "{{Questbox|id=" + str(700 + index) + "|name=" + title + "|side=Both|previous=None|description=" + account + "}}"
        cap = normalize_wikitext(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=900 + index,
            revision_id=1000 + index, canonical_title=title,
            canonical_url="https://warcraft.wiki.gg/wiki/" + title.replace(" ", "_")),
            raw_object_hash=active.store.put_raw(raw.encode()))
        active.store.put_capture(cap)
        added.append(cap)
    active._extend(active.view.model_copy(update={"capture_digests": (*active.view.capture_digests, *(cap.digest for cap in added))}))
    for cap in added:
        doc = "doc-" + cap.digest[:12]
        for field in cap.fields:
            if field.text:
                delivered.update(row["evidence_id"] for row in active.library.read(doc, selection="field:" + field.id)["units"])
    quests = observe_quests(active.library, delivered, offer_variants=active.quest_offer_variants(delivered))
    quest = next(q for q in quests if q.document_id == args["document_id"])
    external = [q for q in quests if q.key != quest.key]
    variant = quest.offer_variants[0]
    previous = quest.field_evidence["previous"][0]
    description = next(eid for eid in variant.evidence_ids
                       if active.library.record(eid).get("field_id") == "quest:description")
    entry = dict(route_key="opening-call", quest_key=quest.key, kind="unresolved", faction=variant.faction,
        giver_name=variant.giver_name, faction_evidence_ids=variant.evidence_ids,
        principal_evidence_ids=[description], safe_surface_evidence_ids=[description],
        title="A Call for Help", call_to_action="Hear the commander's appeal in town.",
        reason="The introductory account is known; prior completion precision is not.", offer_variant_id=variant.id,
        prerequisite_dispositions=[dict(target_url=q.wiki_url, disposition="unresolved", story_relation="external",
            evidence_ids=[previous, *q.field_evidence["description"]], reason="A distinct farm account.") for q in external],
        variant_requirement_dispositions=[dict(source_evidence_id=previous, applicability="unresolved",
            evidence_ids=[previous], reason="Neither conjunction is established.")])
    group = StoryGroup.model_validate(dict(key="town-records", identity_anchor_quest_key=quest.key,
        member_quest_keys=[quest.key], disposition="major", significance_reason="The town's records matter.",
        evidence_ids=[description], joins=[], entries=[entry], gaps=["Readiness precision remains unknown."]))
    question = Question(key="farm-completion-rule", question="Must both earlier farm tasks be complete?",
        affected_keys=[group.key, quest.key, "opening-call"], material=True, status="open",
        evidence_ids=[previous], resolution_or_null=None, next_discriminating_source_or_null="A dependency source.")
    boundary = BoundaryCheckPayload(entry_situation="The town is receiving an initial appeal for help.",
        entry_basis_evidence_ids=[description], constraints=[], safe_material_to_retain=[], findings=[],
        open_questions=[], disposition="pass")
    owners = {"prerequisite_applicability": entry["variant_requirement_dispositions"],
              "access": entry["prerequisite_dispositions"],
              "story_source_gap": {"question": question.model_dump(mode="json"), "gaps": group.gaps},
              "entry_completeness": {"kind": "unresolved", "map": None},
              "selection": {"question": question.model_dump(mode="json"), "coverage": False}}
    omissions = [StoryOmission(quest_key=q.key, reason="Separate farm account.", evidence_ids=q.evidence_ids) for q in external]
    values = dict(page_id="zone-town", question=question, group=group, quests=quests, route_key="opening-call",
        requirement_evidence_id=previous, boundary=boundary, depiction_key="initial-campaign", location_label="The town",
        source_phase_packet_sha256=digest({"delivered": sorted(delivered)}), owner_records=owners,
        omissions=omissions, library=active.library, offered_evidence_ids=delivered)
    try:
        yield dict(values=values, active=active, calls=calls, description=description)
    finally:
        active.close()


def decision_for(inputs, proof):
    packet = inputs.packet()
    return EntryClaimScopeDecision.model_validate(dict(input_sha256=inputs.revision_sha256,
        question_revision_sha256=packet["question_revision_sha256"],
        requirement_evidence_id=packet["requirement_evidence_id"], disposition="personal_readiness_only",
        claim=packet["claim"], opening_support=[dict(aspect=aspect, verdict="supported", evidence_ids=[proof],
            reason="Independent original-based interpretation of this aspect.") for aspect in CLAIM_ASPECTS],
        competing_interpretations=[dict(mode=mode, target_urls=packet["requirement_targets"],
            invariant_claim=packet["claim"], changes_only="personal_readiness",
            evidence_ids=[proof, packet["requirement_evidence_id"]], reason="Only earlier completion state differs.")
            for mode in ("all_of", "any_of")], retained_question=packet["question"],
        retained_precision="Which external farm tasks must be complete.",
        preserved_omissions_sha256=digest(packet["preserved_omissions"]), owner_bindings=packet["owner_bindings"],
        reason="The narrow initial claim has the same supported meaning in both interpretations."))


def validate(decision, inputs, values):
    return validate_entry_claim_scope(decision, inputs=inputs, library=values["library"],
                                     offered_evidence_ids=values["offered_evidence_ids"])


def test_readiness_scope_preserves_all_original_records_and_five_owners(scope):
    values = scope["values"]
    before = deepcopy({key: value.model_dump(mode="json") if hasattr(value, "model_dump") else
                       [x.model_dump(mode="json") for x in value] if key in {"quests", "omissions"} else value
                       for key, value in values.items() if key not in {"library", "offered_evidence_ids"}})
    inputs = entry_claim_scope_inputs(**values)
    phase_packet = inputs.review_packet()
    assert phase_packet["input_sha256"] == inputs.revision_sha256
    assert phase_packet["preserved_omissions_sha256"] == digest(phase_packet["scope_review_inputs"]["preserved_omissions"])
    decision = decision_for(inputs, scope["description"])
    receipt = validate(decision, inputs, values)
    assert set(dict(receipt.owner_bindings)) == set(ENTRY_SCOPE_OWNERS)
    for owner in ENTRY_SCOPE_OWNERS:
        assert receipt.for_owner(owner, inputs=inputs, current_record=values["owner_records"][owner]) == values["requirement_evidence_id"]
    assert values["question"].status == "open" and values["question"].material
    assert values["group"].entries[0].kind == "unresolved"
    assert all(row.disposition == "unresolved" for row in values["group"].entries[0].prerequisite_dispositions)
    for key, expected in before.items():
        current = values[key]
        if hasattr(current, "model_dump"):
            current = current.model_dump(mode="json")
        elif key in {"quests", "omissions"}:
            current = [x.model_dump(mode="json") for x in current]
        assert current == expected
    assert len(scope["calls"]) == 2  # Only the fixture's mocked provider responses.


@pytest.mark.parametrize("change", ["owner", "same_story", "member", "missing_account", "resolved", "mixed_question",
    "unknown_audience", "wrong_contact", "missing_variant", "known_conjunction", "partial_field", "boundary", "undelivered",
    "unlinked_question", "context_original", "derived_original", "foreign_reader"])
def test_inputs_refuse_unknown_true_claim_or_unbound_scope(scope, change):
    values = scope["values"]
    entry = values["group"].entries[0]
    quest = next(q for q in values["quests"] if q.key == entry.quest_key)
    if change == "owner":
        values["owner_records"].pop("selection")
    elif change == "same_story":
        entry.prerequisite_dispositions[0].story_relation = "same_story"
    elif change == "member":
        values["group"].member_quest_keys.append(next(q.key for q in values["quests"] if q.key != entry.quest_key))
    elif change == "missing_account":
        entry.prerequisite_dispositions[0].evidence_ids = [values["requirement_evidence_id"]]
    elif change == "resolved":
        values["question"].status = "resolved"
    elif change == "mixed_question":
        values["question"].affected_keys.append("another-story")
    elif change == "unknown_audience":
        entry.faction = "unknown"
    elif change == "wrong_contact":
        entry.giver_name = "A later recipient"
    elif change == "missing_variant":
        entry.offer_variant_id = None
    elif change == "known_conjunction":
        next(r for r in quest.relations if r.direction == "previous").mode = "all_of"
    elif change == "partial_field":
        values["library"]._records[values["requirement_evidence_id"]]["end"] -= 1
    elif change == "boundary":
        values["boundary"].disposition = "blocked"
    elif change == "undelivered":
        values["offered_evidence_ids"].remove(scope["description"])
    elif change == "unlinked_question":
        values["question"].evidence_ids = [scope["description"]]
    elif change == "context_original":
        values["library"]._records[scope["description"]]["kind"] = "context"
    elif change == "derived_original":
        values["library"]._records[scope["description"]]["source_provenance"] = "legacy_derived_parser_observation"
    else:
        lib = values["library"]
        lib.source_view = lib.source_view.model_copy(update={"capture_digests": ()})
    with pytest.raises(ValueError):
        entry_claim_scope_inputs(**values)


@pytest.mark.parametrize("change", ["input", "question", "answer", "claim", "phase", "omission", "owner", "owner_hash",
    "unknown_start", "missing_phase", "one_interpretation", "changed_targets", "changed_invariant", "unread_proof"])
def test_decision_cannot_answer_questions_or_bypass_real_unknowns(scope, change):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    decision = decision_for(inputs, scope["description"])
    if change == "input":
        decision.input_sha256 = "0" * 64
    elif change == "question":
        decision.question_revision_sha256 = "0" * 64
    elif change == "answer":
        decision.retained_question.status = "resolved"
        decision.retained_question.resolution_or_null = "Both are required."
    elif change == "claim":
        decision.claim.call_to_action = "Everyone can accept immediately."
    elif change == "phase":
        decision.claim.depiction_key = "after-the-conflict"
    elif change == "omission":
        decision.preserved_omissions_sha256 = "0" * 64
    elif change == "owner":
        decision.owner_bindings.pop()
    elif change == "owner_hash":
        decision.owner_bindings[0].record_sha256 = "0" * 64
    elif change == "unknown_start":
        decision.opening_support[0].verdict = "uncertain"
    elif change == "missing_phase":
        decision.opening_support = [x for x in decision.opening_support if x.aspect != "local_phase"]
    elif change == "one_interpretation":
        decision.competing_interpretations.pop()
    elif change == "changed_targets":
        decision.competing_interpretations[0].target_urls[0] = "https://warcraft.wiki.gg/wiki/Another_start"
    elif change == "changed_invariant":
        decision.competing_interpretations[0].invariant_claim.contact_name = "Another contact"
    else:
        decision.opening_support[0].evidence_ids = ["unread"]
    with pytest.raises(ValueError):
        validate(decision, inputs, values)


def test_receipt_does_not_follow_changed_owner_or_source_state(scope):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    decision = decision_for(inputs, scope["description"])
    receipt = validate(decision, inputs, values)
    with pytest.raises(ValueError, match="owner"):
        receipt.for_owner("selection", inputs=inputs, current_record={"coverage": True})
    values["owner_records"]["entry_completeness"]["map"] = "new-map"
    changed = entry_claim_scope_inputs(**values)
    with pytest.raises(ValueError, match="Stale"):
        receipt.for_owner("access", inputs=changed, current_record=values["owner_records"]["access"])
    with pytest.raises(ValueError, match="source reader or actual delivery"):
        validate_entry_claim_scope(decision, inputs=inputs, library=values["library"],
                                  offered_evidence_ids=set(values["offered_evidence_ids"]) | {"future"})


def test_independent_phase_can_decline_without_granting_scope(scope):
    values = scope["values"]
    inputs = entry_claim_scope_inputs(**values)
    for disposition in ("uncertain", "rejected"):
        review = EntryClaimScopeReview(disposition=disposition, decision=None, reason="The positive scene proof is insufficient.")
        assert validate_entry_claim_scope_review(review, inputs=inputs, library=values["library"],
            offered_evidence_ids=values["offered_evidence_ids"]) is None
    with pytest.raises(ValueError):
        EntryClaimScopeReview(disposition="supported", decision=None, reason="Cannot infer approval from missing decision.")
