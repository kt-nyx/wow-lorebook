"""Item acquisition can retain original optional referrals without inventing gates."""

from copy import deepcopy

import pytest
from test_guide_story_access import bind, letter_access, validate

from pipeline.research.guide_stories import (
    EntryPrerequisite,
    observe_quests,
    story_family_id,
    story_invitations,
)

# Exact retained Bad Medicine Previous value from the North -02 original field.
# The acquisition offer and item below still use the existing synthetic fixture.
OPTIONAL_PREVIOUS = "[[Hero's Call: Northern Stranglethorn Vale!]], [[Rebels Without a Clue]] (both optional)"


def optional_access(tmp_path, *, disposition="optional_breadcrumb", previous=OPTIONAL_PREVIOUS, **kwargs):
    case = letter_access(tmp_path, access_previous=previous, **kwargs)
    relation = next(item for item in case.access.relations if item.direction == "previous")
    entry = case.payload.groups[0].entries[0]
    entry.access_anchor.prerequisite_dispositions = [EntryPrerequisite(
        target_url=target, disposition=disposition, story_relation="external",
        evidence_ids=relation.evidence_ids,
        reason="The acquisition offer explicitly identifies these referrals as optional.")
        for target in relation.targets]
    return case


@pytest.mark.parametrize("disposition", ["optional_breadcrumb", "nonblocking"])
def test_original_optional_referrals_validate_and_survive_item_map_binding(tmp_path, disposition):
    case = optional_access(tmp_path, disposition=disposition)
    previous = next(item for item in case.access.relations if item.direction == "previous")
    assert previous.raw_value.strip() == OPTIONAL_PREVIOUS
    assert previous.mode == "unknown" and len(previous.targets) == 2
    assert case.access.entry_gaps and {issue.code for issue in case.access.entry_issues} == {"predecessor"}
    before = [quest.model_dump(mode="json") for quest in case.quests]
    original = deepcopy(case.library.record(previous.evidence_ids[0]))

    validate(case)
    resolution = bind(case)
    retained = resolution.story_access["item_access"]["prerequisite_dispositions"]
    assert {row["target_url"] for row in retained} == set(previous.targets)
    assert all(row["disposition"] == disposition and set(previous.evidence_ids) <= set(row["evidence_ids"])
               for row in retained)
    entry = case.payload.groups[0].entries[0]
    family = story_family_id("zone-harbor-march", case.narrative) + "-" + entry.route_key
    cards, gaps = story_invitations(case.payload, zone_id="zone-harbor-march", quests=case.quests,
                                   maps={family: resolution})
    assert not gaps and len(cards) == 1
    assert cards[0].map_target.quest_id == case.access.quest_id
    assert [quest.model_dump(mode="json") for quest in case.quests] == before
    assert case.library.record(previous.evidence_ids[0]) == original


@pytest.mark.parametrize("fault", ["missing", "mandatory", "unresolved", "duplicate", "unrelated-proof", "unread-proof"])
def test_optional_item_access_requires_every_disposition_and_its_delivered_original(tmp_path, fault):
    case = optional_access(tmp_path)
    conditions = case.payload.groups[0].entries[0].access_anchor.prerequisite_dispositions
    offered = set(case.offered)
    if fault == "missing":
        conditions.pop()
    elif fault in {"mandatory", "unresolved"}:
        conditions[0].disposition = fault
    elif fault == "duplicate":
        conditions.append(conditions[0].model_copy(deep=True))
    elif fault == "unrelated-proof":
        conditions[0].evidence_ids = case.narrative.field_evidence["description"]
    else:
        offered.difference_update(case.access.field_evidence["previous"])
    with pytest.raises(ValueError):
        validate(case, offered=offered)


@pytest.mark.parametrize("disposition", ["mandatory", "unresolved"])
def test_unknown_multi_predecessor_still_blocks_without_an_affirmative_nonblocking_decision(tmp_path, disposition):
    case = optional_access(tmp_path, previous="[[Supply Audit]], [[Camp Welcome]]", disposition=disposition)
    assert case.access.relations[0].mode == "unknown"
    with pytest.raises(ValueError, match="Item acquisition still has unresolved"):
        validate(case)


def test_nonempty_unexpanded_acquisition_previous_cannot_be_disposed_as_a_list(tmp_path):
    case = optional_access(tmp_path, previous="{{UnknownReferral}}")
    assert case.access.relations[0].targets == []
    with pytest.raises(ValueError, match="Item acquisition still has unresolved"):
        validate(case)


def test_nonblocking_referrals_do_not_discharge_unknown_acquisition_faction(tmp_path):
    case = optional_access(tmp_path, access_faction="Unrecorded")
    assert case.access.faction == "unknown"
    assert {issue.code for issue in case.access.entry_issues} == {"predecessor", "faction"}
    with pytest.raises(ValueError, match="Item acquisition still has unresolved"):
        validate(case)


def test_nonblocking_referrals_do_not_discharge_a_partial_original_giver(tmp_path):
    case = optional_access(tmp_path)
    whole = case.access.giver_evidence_ids[0]
    record = case.library.record(whole)
    partial = case.library.read(case.access.document_id, selection="field:" + record["field_id"], max_chars=1)
    offered = (case.offered - {whole}) | {unit["evidence_id"] for unit in partial["units"]}
    observed = observe_quests(case.library, offered)
    replacement = next(quest for quest in observed if quest.key == case.access.key)
    assert {issue.code for issue in replacement.entry_issues} == {"predecessor", "partial"}
    case.quests = [replacement if quest.key == replacement.key else quest for quest in case.quests]
    case.access = replacement
    with pytest.raises(ValueError, match="Item acquisition still has unresolved"):
        validate(case, offered=offered)


@pytest.mark.parametrize("legacy", ["untyped", "additional"])
def test_unknown_legacy_item_access_gap_is_never_silently_discharged(tmp_path, legacy):
    case = optional_access(tmp_path)
    if legacy == "untyped":
        case.access.entry_issues = []
    else:
        case.access.entry_gaps.append("Retained older entry issue without a typed assessment")
    with pytest.raises(ValueError, match="Item acquisition still has unresolved"):
        validate(case)


@pytest.mark.parametrize("fault", ["wrong-contact", "wrong-item", "unrelated-acquisition", "unread-item", "wrong-faction"])
def test_disposed_optional_referrals_leave_whole_item_access_validation_in_force(tmp_path, fault):
    case = optional_access(tmp_path, **({"item_link": "Supply Audit"} if fault == "unrelated-acquisition" else {}))
    entry = case.payload.groups[0].entries[0]
    offered = set(case.offered)
    if fault == "wrong-contact":
        entry.giver_name = "Another Courier"
    elif fault == "wrong-item":
        entry.access_anchor.item_name = "Another Letter"
    elif fault == "unread-item":
        offered.difference_update(case.item_ids)
    elif fault == "wrong-faction":
        entry.faction = "horde"
    with pytest.raises(ValueError):
        validate(case, offered=offered)


def test_an_actual_mandatory_external_gate_stays_required_and_is_retained(tmp_path):
    case = letter_access(tmp_path)
    validate(case)
    retained = bind(case).story_access["item_access"]["prerequisite_dispositions"]
    assert len(retained) == 1 and retained[0]["disposition"] == "mandatory"
    assert retained[0]["target_url"] == case.gate.wiki_url
    entry = case.payload.groups[0].entries[0]
    entry.access_anchor.prerequisite_dispositions.clear()
    with pytest.raises(ValueError):
        validate(case)
