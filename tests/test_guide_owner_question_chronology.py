"""Later source/map assessments do not become an earlier story's input."""
from types import SimpleNamespace

import pytest

from pipeline.research.guide_owner_inputs import _entry_question_owner_baseline
from pipeline.research.models import Question


def question(proof, *, key="initial-position"):
    return Question(key=key, question="Where is the initial offer available?", material=True,
        affected_keys=["route-fixture"], evidence_ids=proof, status="open",
        next_discriminating_source_or_null="Initial offer original", resolution_or_null=None)


def phase(questions, *, prior=(), context=(), created="2026-11-24T09:01:00+00:00", story=False, subject="zone-fixture",
          retained_story=None):
    # These are explicitly preauthenticated unit inputs. Native authentication
    # remains separate and has real prefix/metadata/future-proof negatives.
    packet = {"prior_source_questions": [q.model_dump(mode="json") for q in prior],
        "context_source_questions": [q.model_dump(mode="json") for q in context]}
    if retained_story is not None:
        packet["retained_story_decisions"] = {"source_gaps": [q.model_dump(mode="json") for q in retained_story]}
    return SimpleNamespace(packet=packet,
        artifact={"header": {"created_at": created, "subject_id": subject},
            "payload": {"source_gaps" if story else "questions": [q.model_dump(mode="json") for q in questions]}})


def test_earlier_story_uses_own_prior_and_context_then_later_map_adds_proof():
    old = question(["earlier-original"])
    contextual = question(["context-original"], key="access-condition")
    later = old.model_copy(update={"evidence_ids": [*old.evidence_ids, "later-map-original"]})
    story = SimpleNamespace(source_gaps=[old, contextual])
    own = phase(story.source_gaps, prior=[old], context=[old, contextual], story=True)
    mapped = phase([later, contextual], prior=story.source_gaps, created="2026-11-24T09:02:00+00:00")
    baseline = _entry_question_owner_baseline(story, [later, contextual], story_phase=own, question_phases=[mapped])
    assert baseline == [old, old, contextual]
    assert "later-map-original" not in {eid for q in baseline for eid in q.evidence_ids}
    assert story.source_gaps == [old, contextual] and mapped.artifact["payload"]["questions"][0]["evidence_ids"] == later.evidence_ids


def test_normal_context_collection_order_is_not_reordered_by_prior_story_subset():
    first = question(["source-original"], key="source-question")
    prior = question(["story-original"])
    story = SimpleNamespace(source_gaps=[prior])
    own = phase([prior], prior=[prior], context=[first, prior], story=True)
    assert _entry_question_owner_baseline(story, [first, prior], story_phase=own,
        question_phases=[]) == [prior, first, prior]


@pytest.mark.parametrize("defect", ["unproved-successor", "lost-prior-proof", "earlier-map", "other-page", "wrong-predecessor", "stale-current"])
def test_current_question_needs_its_own_later_owner_and_preserves_prior_proof(defect):
    old = question(["earlier-original"])
    later = old.model_copy(update={"evidence_ids": [*old.evidence_ids, "later-map-original"]})
    story = SimpleNamespace(source_gaps=[old])
    own = phase([old], prior=[old], story=True)
    current = later
    mapped = phase([later], prior=[old], created="2026-11-24T09:02:00+00:00")
    if defect == "unproved-successor":
        current = later.model_copy(update={"evidence_ids": [*later.evidence_ids, "unowned-original"]})
    elif defect == "lost-prior-proof":
        current = later.model_copy(update={"evidence_ids": ["later-map-original"]})
        mapped = phase([current], prior=[old], created="2026-11-24T09:02:00+00:00")
    elif defect == "earlier-map":
        mapped = phase([later], prior=[old], created="2026-11-24T09:00:00+00:00")
    elif defect == "other-page":
        mapped = phase([later], prior=[old], created="2026-11-24T09:02:00+00:00", subject="other-zone")
    elif defect == "wrong-predecessor":
        incorrect = old.model_copy(update={"evidence_ids": [*old.evidence_ids, "unowned-predecessor-proof"]})
        mapped = phase([later], prior=[incorrect], created="2026-11-24T09:02:00+00:00")
    else:
        current = old
    with pytest.raises(ValueError):
        _entry_question_owner_baseline(story, [current], story_phase=own, question_phases=[mapped])


def test_known_qualified_host_augmentation_keeps_its_exact_baseline():
    old = question(["earlier-original"])
    retained = old.model_copy(update={"evidence_ids": [*old.evidence_ids, "qualified-retained-original"]})
    story = SimpleNamespace(source_gaps=[retained])
    own = phase([old], prior=[old], story=True)
    assert _entry_question_owner_baseline(story, [retained], story_phase=own, question_phases=[],
        augmented_questions=[retained]) == [retained]


@pytest.mark.parametrize("defect", [None, "dropped-story", "dropped-landmark", "dropped-audience", "unowned-map-proof"])
def test_correction_story_subset_preserves_full_source_collection_and_its_later_owner(defect):
    story_questions = [question([f"story-proof-{index}"], key=f"story-question-{index}") for index in range(6)]
    contextual = [question([f"source-proof-{index}"], key=key).model_copy(update={
        "status": "resolved", "resolution_or_null": "The original source assessment is retained.",
        "next_discriminating_source_or_null": None}) for index, key in enumerate(("landmark-selection", "audience-targets"))]
    full_source = [*story_questions, *contextual]
    later = contextual[1].model_copy(update={"evidence_ids": [*contextual[1].evidence_ids, "map-owner-proof"]})
    current = [*story_questions, contextual[0], later]
    story = SimpleNamespace(source_gaps=list(story_questions))
    own = phase(story_questions, prior=full_source, retained_story=story_questions, story=True)
    mapped = phase(current, prior=full_source, created="2026-11-24T09:02:00+00:00")
    map_phases = [mapped]
    if defect == "dropped-story":
        story.source_gaps = story.source_gaps[1:]
    elif defect == "dropped-landmark":
        current = [row for row in current if row.key != contextual[0].key]
    elif defect == "dropped-audience":
        current = [row for row in current if row.key != contextual[1].key]
    elif defect == "unowned-map-proof":
        map_phases = []
    if defect is not None:
        with pytest.raises(ValueError):
            _entry_question_owner_baseline(story, current, story_phase=own, question_phases=map_phases)
        return
    baseline = _entry_question_owner_baseline(story, current, story_phase=own, question_phases=map_phases)
    assert baseline == full_source and len(baseline) == 8
    assert story.source_gaps == story_questions and len(story.source_gaps) == 6
    assert "map-owner-proof" not in {eid for row in baseline for eid in row.evidence_ids}
    assert mapped.artifact["payload"]["questions"] == [row.model_dump(mode="json") for row in current]
