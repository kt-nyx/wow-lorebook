"""The opt-in assignment reaches real planner/writer packet projections.

Only native model transport is replaced; no generation or prose-quality claim
is made. Source preparation, plan finalization and packet projections stay real.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_guide_authoring import plain_page
from test_guide_planning_inputs import fixture

from pipeline.research.guide_authoring import PlanProposal
from pipeline.research.guide_history_experiment import history_experiment_guidance
from pipeline.research.guide_workflow import _compose_guide


class WriterReached(Exception):
    pass


def transport_run(f):
    calls, saved = [], {}

    def phase(_page_id, name, _role, model, instruction, packet, **_options):
        calls.append((name, deepcopy(packet), instruction))
        if model is PlanProposal:
            return SimpleNamespace(payload=f.proposal, offered=set(f.owner.source_records))
        raise WriterReached

    run = SimpleNamespace(
        library=f.run.library,
        config=SimpleNamespace(editorial_input_target=40000, targeted_research_turns=4, guide_revision_limit=0),
        save=lambda name, value: saved.update({name: deepcopy(value)}),
        remaining_before_phase=lambda *_args: 2,
        phase=phase,
    )
    return run, calls, saved


def length_reference(f):
    page = plain_page().model_dump(mode="json")
    page["zone_id"] = f.selection.page_id
    return page


@pytest.mark.parametrize("experimental", [False, True])
def test_profile_arrives_at_internal_planner_and_writer_only_when_requested(tmp_path, monkeypatch, experimental):
    f = fixture(tmp_path, monkeypatch)
    run, calls, saved = transport_run(f)
    reference = length_reference(f)
    before = deepcopy(reference)
    options = {"history_experiment_reference": reference} if experimental else {}
    with pytest.raises(WriterReached):
        _compose_guide(run, f.basis, f.selection, depiction_key="standing", **options)
    assert [name for name, _, _ in calls] == ["guide-plan-0", "guide-draft-0"]
    path = f"editorial/{f.selection.page_id}/history-experiment.json"
    for _, packet, _ in calls:
        if experimental:
            assert packet["history_experiment"] == history_experiment_guidance(reference)
            assert packet["history_experiment"]["target_ratio"] == 1.0
            assert packet["history_experiment"]["factual_authority"] is False
            assert "chapters" not in packet["history_experiment"]
        else:
            assert "history_experiment" not in packet
    assert (path in saved) is experimental
    if experimental:
        assert saved[path] == calls[0][1]["history_experiment"]
        assert saved[path] == calls[1][1]["history_experiment"]
    assert reference == before


@pytest.mark.parametrize("fault", ["identity", "old_checkpoint", "old_instruction", "old_guidance"])
def test_mismatched_or_mixed_revision_requests_fail_before_any_model_phase(tmp_path, monkeypatch, fault):
    f = fixture(tmp_path, monkeypatch)
    run, calls, saved = transport_run(f)
    reference = length_reference(f)
    options = {"history_experiment_reference": reference}
    if fault == "identity":
        reference["zone_id"] = "zone-unrelated"
        expected = "same guide identity"
    elif fault == "old_checkpoint":
        options["initial_history_revision"] = object()
        expected = "cannot also request"
    else:
        options["history_revision_instruction" if fault == "old_instruction" else "history_revision_guidance"] = "old" if fault == "old_instruction" else {}
        expected = "requires its qualified prior manuscript"
    with pytest.raises(ValueError, match=expected):
        _compose_guide(run, f.basis, f.selection, depiction_key="standing", **options)
    assert not calls and not saved
    assert not hasattr(run, "guide_output_stage")
