"""Variant-scope correction identifies exactly which own-Wiki fields belong."""

import pytest
from test_guide_stories import payload_for, quest_library

from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    _variant_predecessors,
    observe_quests,
)


def fixture(tmp_path, *, previous="None", **fields):
    library, offered = quest_library(tmp_path, [dict(id=101, title="The Local Appeal", side="Both", previous=previous,
        level="32", faction="Alliance", race="All", **fields)])
    quest = observe_quests(library, offered)[0]
    entry = StoryDecisionPayload.model_validate(payload_for([quest])).groups[0].entries[0]
    return library, offered, quest, entry


def disposition(eid, *, applicability="nonblocking"):
    return dict(source_evidence_id=eid, applicability=applicability, evidence_ids=[eid], reason="The original establishes this scope.")


def assign(entry, rows):
    data = entry.model_dump()
    data["variant_requirement_dispositions"] = rows
    return type(entry).model_validate(data)


@pytest.mark.parametrize("extra", ["level", "faction", "race", "provider-level", "provider-race", "provider-class"])
def test_empty_required_scope_rejects_metadata_rows_with_expected_empty_and_exact_unexpected_ids(tmp_path, extra):
    library, offered, quest, entry = fixture(tmp_path)
    eid = quest.field_evidence[extra][0] if extra in quest.field_evidence else "ev-" + extra
    entry = assign(entry, [disposition(eid)])
    with pytest.raises(ValueError, match="applicability dispositions") as rejected:
        _variant_predecessors(quest, entry, library, offered)
    error = str(rejected.value)
    assert "expected_source_evidence_ids=[]" in error and "missing_source_evidence_ids=[]" in error
    assert f"unexpected_source_evidence_ids={[eid]!r}" in error
    assert f"route={entry.route_key}" in error
    assert _variant_predecessors(quest, assign(entry, []), library, offered) == set()


@pytest.mark.parametrize("sentinel", ["", "None", " N/A ", "-", "—"])
def test_original_previous_sentinels_need_no_disposition(tmp_path, sentinel):
    library, offered, quest, entry = fixture(tmp_path, previous=sentinel)
    assert _variant_predecessors(quest, entry, library, offered) == set()


@pytest.mark.parametrize("sentinel", ["", "None", " All ", "ANY", "N/A", "-", "—"])
def test_literal_restriction_sentinels_need_no_disposition(tmp_path, sentinel):
    library, offered, quest, entry = fixture(tmp_path, requirements=sentinel, classes=sentinel)
    assert _variant_predecessors(quest, entry, library, offered) == set()


def test_feedback_reports_all_missing_unexpected_and_duplicate_fields_without_waiving_requirements(tmp_path):
    library, offered, quest, entry = fixture(tmp_path, previous="[[Earlier Obligation]]", requires="A local restriction")
    previous, requires, level = [quest.field_evidence[name][0] for name in ("previous", "requires", "level")]
    entry = assign(entry, [disposition(previous), disposition(previous), disposition(level)])
    with pytest.raises(ValueError, match="applicability dispositions") as rejected:
        _variant_predecessors(quest, entry, library, offered)
    error = str(rejected.value)
    assert f"expected_source_evidence_ids={sorted([previous, requires])!r}" in error
    assert f"missing_source_evidence_ids={[requires]!r}" in error
    assert f"unexpected_source_evidence_ids={[level]!r}" in error
    assert f"duplicate_source_evidence_ids={[previous]!r}" in error
    entry = assign(entry, [disposition(previous, applicability="applies"), disposition(requires)])
    assert _variant_predecessors(quest, entry, library, offered) == {"https://warcraft.wiki.gg/wiki/Earlier_Obligation"}
    with pytest.raises(ValueError, match="potentially mandatory"):
        _variant_predecessors(quest, assign(entry, [disposition(previous), disposition(requires, applicability="unresolved")]), library, offered)


def test_all_is_a_previous_requirement_not_a_previous_sentinel(tmp_path):
    library, offered, quest, entry = fixture(tmp_path, previous="All")
    eid = quest.field_evidence["previous"][0]
    with pytest.raises(ValueError, match="applicability dispositions") as rejected:
        _variant_predecessors(quest, entry, library, offered)
    assert f"missing_source_evidence_ids={[eid]!r}" in str(rejected.value)
