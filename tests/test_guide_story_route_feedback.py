"""Candidate keys distinguish research entries without splitting their story."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_entries import basis_for
from test_guide_stories import payload_for, quest_library

from pipeline.research.guide_entries import EntrySourcePayload, research_guide_entries
from pipeline.research.guide_stories import (
    StoryDecisionPayload,
    observe_quests,
    validate_story_decisions,
)
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json


def route_candidates(tmp_path):
    library, offered = quest_library(tmp_path)
    quests = observe_quests(library, offered)
    raw = payload_for(quests)
    principal = raw["groups"][0]["entries"][0]
    raw["groups"][0]["entries"].append({**deepcopy(principal),
        "quest_key": quests[1].key, "kind": "later_join"})
    return library, offered, quests, raw


def test_duplicate_principal_later_join_feedback_identifies_both_candidates(tmp_path):
    library, offered, quests, raw = route_candidates(tmp_path)
    with pytest.raises(ValueError) as rejected:
        validate_story_decisions(StoryDecisionPayload.model_validate(raw), quests=quests,
            library=library, offered_evidence_ids=offered)
    message = str(rejected.value)
    for detail in ("group=records", "route=shared-main", "first_quest=quest-101", "first_kind=principal",
                   "duplicate_quest=quest-102", "duplicate_kind=later_join", "distinct route_key"):
        assert detail in message


def test_entry_outside_group_has_separate_actionable_feedback(tmp_path):
    library, offered, quests, raw = route_candidates(tmp_path)
    raw["groups"][0]["entries"][0]["quest_key"] = "quest-unknown"
    with pytest.raises(ValueError) as rejected:
        validate_story_decisions(StoryDecisionPayload.model_validate(raw), quests=quests,
            library=library, offered_evidence_ids=offered)
    message = str(rejected.value)
    assert "must belong to its story group" in message and "Duplicate" not in message
    assert all(detail in message for detail in ("group=records", "route=shared-main", "quest=quest-unknown", "kind=principal"))


def test_distinct_candidate_aliases_keep_later_join_in_same_story(tmp_path):
    library, offered, quests, raw = route_candidates(tmp_path)
    raw["groups"][0]["entries"][1]["route_key"] = "later-vigil"
    payload = StoryDecisionPayload.model_validate(raw)
    validate_story_decisions(payload, quests=quests, library=library, offered_evidence_ids=offered)
    assert len(payload.groups) == 1
    assert [(entry.quest_key, entry.kind) for entry in payload.groups[0].entries] == [
        ("quest-101", "principal"), ("quest-102", "later_join")]


@pytest.mark.parametrize("remaining,expected", [(96, 4), (9, 3), (8, 2), (6, None)])
def test_entry_grouping_turns_remain_clamped_above_six_reserved_checks(tmp_path, monkeypatch, remaining, expected):
    library, offered = quest_library(tmp_path)
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    calls = []

    def grouping(_run, _page, *, quests, **kwargs):
        calls.append(kwargs["max_turns"])
        assert kwargs["max_turns"] <= remaining - 6
        return StoryDecisionPayload.model_validate(payload_for(quests))

    def sources(_page, name, *_args, **_kwargs):
        assert name == "guide-entry-sources"
        return SimpleNamespace(payload=EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[]),
            offered=offered, artifact_path=None)

    monkeypatch.setattr("pipeline.research.guide_entries.adjudicate_stories", grouping)
    run = SimpleNamespace(library=library,
        config=SimpleNamespace(editorial_input_target=10_000_000, targeted_research_turns=16),
        directory=tmp_path / "run", phase=sources,
        remaining_before_phase=lambda _role, phase: remaining if "major-stories" in phase else 96,
        save=lambda path, value: atomic_json(tmp_path / "run" / path, value))
    if expected is None:
        with pytest.raises(ValueError, match="reserved entry/plan checks"):
            research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"])
        assert not calls
    else:
        research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"])
        assert calls == [expected]
