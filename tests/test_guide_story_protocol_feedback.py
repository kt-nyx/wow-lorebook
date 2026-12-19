"""Bounded story repairs see exact addresses and source requirements."""
from copy import deepcopy

import pytest
from test_guide_opening_contact import contact_case
from test_guide_stories import payload_for, quest_library

from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    validate_opening_contact,
    validate_story_decisions,
)


@pytest.mark.parametrize("fault", [None, "missing_target", "wrong_proof", "mandatory", "untyped", "faction"])
def test_normal_principal_uses_only_complete_typed_nonblocking_predecessor_dispositions(tmp_path, fault):
    library, offered = quest_library(tmp_path, [{"id": 201, "title": "The First Appeal", "side": "Alliance",
        "previous": "[[A Road Notice]], [[A Camp Notice]] (both optional)"}])
    quests = observe_quests(library, offered)
    quest = quests[0]
    data = payload_for(quests)
    relation = quest.relations[0]
    conditions = [{"target_url": target, "disposition": "optional_breadcrumb", "story_relation": "external",
        "evidence_ids": relation.evidence_ids, "reason": "Both exact referrals are explicitly optional in their original field."}
        for target in relation.targets]
    data["groups"][0]["entries"][0]["prerequisite_dispositions"] = conditions
    if fault == "missing_target":
        conditions.pop()
    elif fault == "wrong_proof":
        conditions[0]["evidence_ids"] = quest.field_evidence["description"]
    elif fault == "mandatory":
        conditions[0]["disposition"] = "mandatory"
    elif fault == "untyped":
        quest.entry_issues.clear()
    elif fault == "faction":
        quest.entry_gaps.append("Unresolved faction eligibility")
    before = deepcopy(quest.model_dump(mode="json"))
    if fault:
        with pytest.raises(ValueError, match="group=records; route=shared-main; quest=quest-201"):
            validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library,
                offered_evidence_ids=offered)
    else:
        validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library,
            offered_evidence_ids=offered)
    assert quest.model_dump(mode="json") == before


def test_external_condition_feedback_identifies_route_target_document_and_delivered_original(tmp_path):
    library, offered = quest_library(tmp_path, [
        {"id": 201, "title": "The First Appeal", "side": "Alliance", "previous": "[[The Camp Duty]]"},
        {"id": 202, "title": "The Camp Duty", "side": "Alliance", "previous": "None"}])
    quests = observe_quests(library, offered)
    first, duty = quests
    data = payload_for(quests, members=[first.key])
    entry = data["groups"][0]["entries"][0]
    entry["prerequisite_dispositions"] = [{"target_url": duty.wiki_url, "disposition": "mandatory",
        "story_relation": "external", "evidence_ids": first.field_evidence["previous"],
        "reason": "This is a separate prior camp duty, not the narrative appeal."}]
    with pytest.raises(ValueError) as failure:
        validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library,
            offered_evidence_ids=offered)
    message = str(failure.value)
    for expected in ("group=records", "route=shared-main", "quest=quest-201", str(duty.wiki_url),
            duty.document_id, duty.field_evidence["description"][0], "prerequisite_dispositions.evidence_ids"):
        assert expected in message
    entry["prerequisite_dispositions"][0]["evidence_ids"].extend(duty.field_evidence["description"])
    validate_story_decisions(StoryDecisionPayload.model_validate(data), quests=quests, library=library,
        offered_evidence_ids=offered)


def test_self_start_feedback_names_conflicting_fields_and_preserves_the_guard(tmp_path):
    case = contact_case(tmp_path, self_start=True)
    entry = case.payload.groups[0].entries[0]
    entry.giver_name = "A preceding assignment's giver"
    with pytest.raises(ValueError) as failure:
        validate_opening_contact(entry, quests=case.quests, library=case.library, offered_evidence_ids=case.offered)
    message = str(failure.value)
    assert entry.route_key in message and entry.quest_key in message
    assert "giver_name=null and access_anchor=null" in message
    assert "preceding assignment" in message
