"""Independent actual-artifact and native/cold tests of accepted baseline reuse."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
import story_reconciliation_fixture as fixture
from story_reconciliation_fixture import original_records
from test_guide_correction_contracts import correction as correction

from pipeline.research.guide_correction_contracts import parse_correction_request_json
from pipeline.research.guide_entry_proposals import current_story_baseline
from pipeline.research.guide_stories import QuestObservation, StoryDecisionPayload
from pipeline.research.guide_story_reconciliation import validate_story_group_reconciliation
from pipeline.research.models import Question
from pipeline.research.runtime import canonical_bytes


def actual_case():
    relative = Path("artifacts/story-guide-editorial-20261129/westfall-story-reconciliation-01")
    root = next(p for p in (Path.cwd(), *Path.cwd().parents) if (p / relative).is_dir())
    folder = root / relative
    semantic = json.loads((folder / "source-seed/semantic-input-roles.json").read_bytes())
    request = parse_correction_request_json((folder / "request.json").read_bytes())
    entries = semantic["entries"]
    prior = StoryDecisionPayload.model_validate_json(canonical_bytes(entries["story_decisions"]))
    questions = [Question.model_validate_json(canonical_bytes(q)) for q in entries["source_questions"]]
    quests = [QuestObservation.model_validate_json(canonical_bytes(q)) for q in entries["quests"]]
    return folder, request, prior, questions, quests


def test_actual_accepted_west_source_revision_projects_without_new_question_authority():
    folder, request, prior, questions, quests = actual_case()
    before_bytes = (folder / "source-seed/semantic-input-roles.json").read_bytes()
    baseline = current_story_baseline(prior, questions, request=request)
    old = next(q for q in prior.source_gaps if q.key == "invitation-selection")
    current = next(q for q in questions if q.key == old.key)
    assert old != current and old.status == current.status == "resolved"
    assert next(q for q in baseline.source_gaps if q.key == old.key) == current
    assert all((m.target_key, m.field_name) != (request.page_id, "questions") for m in request.allowed_mutations)
    assert (folder / "source-seed/semantic-input-roles.json").read_bytes() == before_bytes


@pytest.mark.parametrize("defect", ["resolution", "evidence", "status", "source-role", "owner-role", "request-revision", "source-binding", "other-kind"])
def test_actual_unaccepted_or_unbound_question_still_requires_authority(defect):
    _, request, prior, questions, _ = actual_case()
    rows = deepcopy(questions)
    target = next(q for q in rows if q.key == "invitation-selection")
    if defect == "resolution":
        target.resolution_or_null = "A new interpretation has not been accepted."
    elif defect == "evidence":
        target.evidence_ids.append("not-accepted-proof")
    elif defect == "status":
        target.status = "open"
        target.resolution_or_null = None
    elif defect == "request-revision":
        request = request.model_copy(update={"question_revisions": {**request.question_revisions, target.key: "0" * 64}})
    elif defect == "source-binding":
        request = request.model_copy(update={"sources": request.sources.model_copy(update={"reader_view_sha256": "0" * 64})})
    elif defect == "other-kind":
        request = request.model_copy(update={"kind": "missing_entry"})
    elif defect == "source-role":
        context = request.decision_context
        request = request.model_copy(update={"decision_context": context.model_copy(update={"assessment_sets": tuple(
            row for row in context.assessment_sets if row.role != "entry_source_questions")})})
    else:
        context = request.decision_context
        request = request.model_copy(update={"decision_context": context.model_copy(update={"owner_question_versions": tuple(
            row for row in context.owner_question_versions if row.key != target.key)})})
    with pytest.raises(ValueError):
        current_story_baseline(prior, rows, request=request)




class LaterMapAssessment(fixture.MappedPairRunner):
    def response(self, prompt):
        action = super().response(prompt)
        terminal = prompt["enabled_actions"][-1]["name"]
        packet, records, _ = original_records(prompt)
        page = packet.get("subject", {}).get("id")
        if page == "zone-grove" and terminal == "submit_story_decisions":
            q = Question(key="invitation-destinations", question="Where are the local contacts found?",
                affected_keys=["zone-grove"], material=False, next_discriminating_source_or_null=None,
                status="resolved", evidence_ids=[records[0]["evidence_id"]],
                resolution_or_null="The supplied local accounts identify their starting contacts.")
            action["arguments"]["source_gaps"] = [q.model_dump(mode="json")]
        if page == "zone-grove" and terminal == "submit_entry_maps":
            values = deepcopy(packet["prior_source_questions"])
            target = next(q for q in values if q["key"] == "invitation-destinations")
            target["resolution_or_null"] = "The retained source-backed map starts identify the same local starting contacts."
            action["arguments"]["questions"] = values
        if page == "zone-grove" and terminal == "submit_guide_selection":
            action["arguments"]["questions"] = deepcopy(packet["prior_source_questions"])
        return action


def test_native_source_free_reconciliation_with_later_accepted_map_question_cold_loads(tmp_path, monkeypatch, correction):
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execute_guide_correction
    from pipeline.research.runtime import digest

    monkeypatch.setattr(fixture, "MappedPairRunner", LaterMapAssessment)
    parent = fixture.mapped_pair(tmp_path / "normal", monkeypatch)
    assert parent.report["complete"], parent.report
    f = fixture.correction_request(tmp_path, monkeypatch, parent, correction[0])
    before = f.loaded.entries
    old = next(q for q in before.story_decisions.source_gaps if q.key == "invitation-destinations")
    current = next(q for q in before.source_questions if q.key == old.key)
    assert old != current
    assert f.request.question_revisions[current.key] == digest(current.model_dump(mode="json"))
    parent_bytes = (parent.directory / "run-manifest.json").read_bytes()
    result = execute_guide_correction(f.path, parent.directory, tmp_path / "dispatch-seed", settings=f.settings, campaign_root=f.campaign)
    assert result.report["complete"], result.report
    assert (parent.directory / "run-manifest.json").read_bytes() == parent_bytes
    assert not {"submit_entry_sources", "submit_entry_maps", "submit_guide_plan", "submit_guide_draft"} & set(f.runner.calls)
    cold = load_parent_inputs(f.child, "zone-grove", seed_root=tmp_path / "cold-seed")
    assert cold.entries.source_questions == before.source_questions
    assert next(q for q in cold.entries.story_decisions.source_gaps if q.key == old.key) == current
    assert cold.entries.quests == before.quests
    assert cold.library.source_view == f.loaded.library.source_view
    assert all(before.map_resolutions[key] == value for key, value in cold.entries.map_resolutions.items())
    assert f.retired_route not in cold.entries.map_resolutions
    assert f.retired_card.id not in {card.id for card in cold.selection.story_invitations}
    cold.owner_inputs.validate()

    validate_story_group_reconciliation(before.story_decisions, cold.entries.story_decisions, request=f.request, quests=cold.entries.quests)
    for rows in ([], [*cold.entries.story_decisions.source_gaps, current.model_copy(update={"key": "unaccepted-extra-question"})]):
        with pytest.raises(ValueError):
            validate_story_group_reconciliation(before.story_decisions, cold.entries.story_decisions.model_copy(update={"source_gaps": rows}),
                request=f.request, quests=cold.entries.quests)
