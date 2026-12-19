"""Selection reuses qualified work without repeating its full acquisition bookkeeping."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import (
    SelectionProposal,
    selection_packet_projection,
    selection_phase,
    selection_question_map_sources,
)
from pipeline.research.guide_stories import StoryDecisionPayload, observe_quests, story_family_id
from pipeline.research.models import Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json, digest
from pipeline.research.stage import _offered
from tests.test_guide_entries import basis_for, entries_for, selection_unit_owner_inputs
from tests.test_guide_stories import payload_for, quest_library


def test_projection_keeps_originals_qualified_decisions_and_unknowns_without_mutating_input():
    packet = {
        "source_records": {"documents": [{"document_id": "doc-original", "contexts": [
            {"headings": ["Opening conditions"], "passages": [{"evidence_id": "ev-original",
                "text": "The appeal is available only to one faction.", "context_handles": ["scope-original"]}]}]}]},
        "source_selection": {"policy": "original_passages.v1", "mandatory_evidence_ids": ["ev-original"],
            "selected_evidence_ids": ["ev-original"], "omitted_evidence_ids": ["ev-unread-lead"],
            "mandatory_overflow": True, "source_max_chars": 1, "source_serialized_chars": 250,
            "omitted_documents": [{"document_id": "doc-other", "previously_read_passages_omitted": 1}],
            "note": "Omitted passages are not supplied proof."},
        "quest_observations": [{"key": "quest-initial", "faction": "alliance", "unresolved_conditions": ["phase"]}],
        "candidate_inventory": {"candidates": [{"id": "landmark-one"}], "coverage": [{"required": True, "status": "gap"}]},
        "story_decisions": {"groups": [{"entries": [{"kind": "principal", "faction": "alliance"}]}]},
        "qualified_story_cards": [{"id": "story-one", "map_target": {"ui_map_id": 123, "x": 0.1, "y": 0.2}}],
        "map_resolutions": {"route-one": {"status": "qualified", "coordinate_provenance": {"raw_sha256": "retained-proof"}}},
        "prior_source_questions": [{"key": "unknown", "material": True, "status": "open"}],
        "frozen_cast": {"pending_rank_coverage": [{"row_key": "retained-row"}]},
        "child_guides": [{"id": "instance-child", "parent_zone_id": "zone-parent"}],
    }
    before = deepcopy(packet)
    projected, audit = selection_packet_projection(packet, audit_path="editorial/page/selection-metadata-audit.json")
    assert packet == before
    assert "quest_observations" not in projected
    assert audit["quest_observations"] == before["quest_observations"]
    assert audit["source_selection"] == before["source_selection"]
    for key in set(before) - {"quest_observations", "source_selection"}:
        assert projected[key] == before[key]
    summary = projected["source_selection"]
    for key in ("mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids"):
        assert key not in summary
        assert summary[key.removesuffix("_ids") + "_count"] == len(before["source_selection"][key])
    for key in set(before["source_selection"]) - {"mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids"}:
        assert summary[key] == before["source_selection"][key]
    assert projected["selection_metadata_audit"]["artifact_digest"] == digest(audit)
    assert _offered(projected)[:2] == _offered(before)[:2]
    assert not _offered(projected["selection_metadata_audit"])[0]
    assert "ev-unread-lead" not in _offered(projected)[0]
    projected["source_records"]["documents"][0]["contexts"][0]["passages"][0]["text"] = "changed copy"
    assert packet == before


def test_real_selection_phase_saves_exact_audit_and_keeps_host_questions_and_quests(tmp_path, monkeypatch):
    selection_unit_owner_inputs(monkeypatch)
    library, _ids = quest_library(tmp_path, [{"id": 101, "title": "The Initial Appeal", "side": "Alliance"}])
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    quests = tuple(observe_quests(library, basis.offered_evidence_ids))
    eid = next(iter(basis.offered_evidence_ids))
    question = Question(key="opening-condition", question="Is the required initial offer available in this phase?",
        affected_keys=["zone-grove"], material=True, status="open", evidence_ids=[eid],
        next_discriminating_source_or_null="An original condition account", resolution_or_null=None)
    entries = replace(entries_for(basis), quests=quests, source_questions=(question,))
    before_quests = [quest.model_dump(mode="json") for quest in entries.quests]
    before_packet = deepcopy(entries.source_packet)
    saved, seen = {}, {}

    def save(path, value):
        saved[path] = deepcopy(value)
        atomic_json(tmp_path / "run" / path, value)

    def phase(_page, _name, _role, _model, _instruction, packet, **kwargs):
        assert kwargs["source_tools"] is False
        assert "quest_observations" not in packet
        seen.update(deepcopy(packet))
        reference = packet["selection_metadata_audit"]
        actual = json.loads((tmp_path / "run" / reference["artifact_path"]).read_text(encoding="utf-8"))
        assert actual == saved[reference["artifact_path"]]
        assert digest(actual) == reference["artifact_digest"]
        assert actual["quest_observations"] == before_quests
        # The selector's required proof is derived from its owned fields, not
        # inherited wholesale from the entry researcher's earlier read pool.
        assert eid in actual["source_selection"]["mandatory_evidence_ids"]
        assert set(actual["source_selection"]["mandatory_evidence_ids"]) < set(
            before_packet["source_selection"]["mandatory_evidence_ids"])
        proposal = SelectionProposal.model_validate(dict(landmarks=[], characters=[], questions=[question.model_dump(mode="json")],
            coverage=[dict(section=section, complete=True, evidence_ids=[eid], reason="The supplied identities are reviewed.")
                      for section in ("landmarks", "story_invitations")]))
        originals = packet_original_records(packet)
        kwargs["semantic_validator"](proposal, set(originals))
        return SimpleNamespace(payload=proposal, offered=set(originals), actual_originals=originals,
                               artifact_path="selection.json")

    run = SimpleNamespace(library=library, config=SimpleNamespace(editorial_input_target=40000), directory=tmp_path / "run",
        remaining_before_phase=lambda *_: 96, phase=phase, save=save)
    result = selection_phase(run, basis, entries)
    assert not result.selection.inventory_complete
    assert question.question in result.selection.inventory_gaps
    assert seen["prior_source_questions"] == [question.model_dump(mode="json")]
    assert entries.source_packet == before_packet
    assert [quest.model_dump(mode="json") for quest in entries.quests] == before_quests


@pytest.mark.parametrize("subject", ["route", "group", "quest", "page", "unrelated"])
def test_empty_question_proof_still_requires_its_typed_map_dependencies(tmp_path, subject):
    library, ids = quest_library(tmp_path, [{"id": 101, "title": "First Appeal", "side": "Both"}])
    quests = tuple(observe_quests(library, ids))
    decisions = StoryDecisionPayload.model_validate(payload_for(list(quests)))
    group = decisions.groups[0]
    route = story_family_id("zone-grove", quests[0]) + "-" + group.entries[0].route_key
    targets = {"route": route, "group": group.key, "quest": quests[0].key,
               "page": "zone-grove", "unrelated": "other-account"}
    # Closed map proof, including its provider dependency, is a different pool
    # from all originals ever read by the entry research owner.
    maps = {route: {"evidence_ids": ["ev-map-original"],
                    "coordinate_provenance": {"offer_variant": {"evidence_ids": ["ev-provider-original"]}}},
            "another-route": {"evidence_ids": ["ev-unrelated-map"]}}
    entries = SimpleNamespace(map_resolutions=maps, quests=quests, story_decisions=decisions)
    question = Question(key="initial-location", question="What is the supported initial position?",
        affected_keys=[targets[subject]], material=True, status="open", evidence_ids=[],
        next_discriminating_source_or_null="Original map proof", resolution_or_null=None)
    actual = selection_question_map_sources(entries, [question], page_id="zone-grove")
    expected = set() if subject == "unrelated" else {"ev-map-original", "ev-provider-original"}
    if subject == "page":
        expected.add("ev-unrelated-map")
    assert actual == expected
