"""Research context stays available without becoming positive quest/map proof."""

from copy import deepcopy

import pytest
from test_guide_inventory import literal_source
from test_guide_maps import observation, qualified_catalog
from test_guide_stories import payload_for

from pipeline.research.guide_maps import resolve_giver_map
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    validate_story_decisions,
)
from pipeline.research.wire import expand_source_records


def quest_and_reference(tmp_path):
    library, capture, doc, units = literal_source(tmp_path, """{{Questbox
|id=101
|name=The First Call
|start=[[Warden Lysa]] {{Co|35|62|Western Plaguelands}}
|side=Both
|previous=None
|description=The wardens ask for help preserving the town's records.
}}
A disputed account.<ref>A vision, not an eyewitness account.</ref>
""", title="The First Call")
    fields = []
    for field in capture.fields:
        if field.text:
            fields.extend(unit["evidence_id"] for unit in library.read(doc, selection="field:" + field.id)["units"])
    handle = next(handle for unit in units for handle in unit.get("context_handles", [])
                  if library._contexts[handle]["kind"] == "source_reference")
    note = library.read_context(handle)["units"][0]
    assert note["kind"] == "source_reference" and note["pointer_status"] == "context_only"
    return library, fields, note


def test_offered_source_reference_preserves_observations_and_context_but_cannot_supply_positive_proof(tmp_path):
    library, fields, note = quest_and_reference(tmp_path)
    expected = observe_quests(library, fields)
    mixed = [*fields, note["evidence_id"]]
    before = deepcopy(library.record(note["evidence_id"]))
    assert observe_quests(library, mixed) == expected
    assert observe_quests(library, [note["evidence_id"]]) == []
    packet = select_guide_sources(library, offered_evidence_ids=mixed, required_evidence_ids=mixed)
    delivered = {row["evidence_id"]: row for row in expand_source_records(packet["source_records"])}
    assert delivered[note["evidence_id"]]["text"] == note["text"]
    assert delivered[note["evidence_id"]]["pointer_status"] == "context_only"
    assert library.record(note["evidence_id"]) == before
    assert note["evidence_id"] not in expected[0].evidence_ids

    raw = payload_for(expected)
    raw["groups"][0]["entries"][0]["principal_evidence_ids"] = [note["evidence_id"]]
    with pytest.raises(ValueError, match="exact retained original"):
        validate_story_decisions(StoryDecisionPayload.model_validate(raw), quests=expected,
            library=library, offered_evidence_ids=mixed)
    candidate = observation(expected[0])
    candidate.coordinate_evidence_id = note["evidence_id"]
    with pytest.raises(ValueError, match="exact retained original"):
        resolve_giver_map(candidate, catalog=qualified_catalog(), library=library,
            offered_evidence_ids=mixed, depiction_key="standing")


@pytest.mark.parametrize("fault", ["context-only", "changed-original", "derived"])
def test_invalid_actual_quest_fields_still_fail_strict_admission(tmp_path, fault):
    library, fields, note = quest_and_reference(tmp_path)
    field = next(eid for eid in fields if library.record(eid)["field_name"] == "description")
    if fault == "context-only":
        library._records[field]["pointer"] = None
        library._records[field]["pointer_status"] = "context_only"
    elif fault == "changed-original":
        library._records[field]["text"] += " A fabricated extra claim."
    else:
        library._records[field]["source_provenance"] = "legacy_derived_parser_observation"
    with pytest.raises(ValueError, match="exact retained original"):
        observe_quests(library, [*fields, note["evidence_id"]])
