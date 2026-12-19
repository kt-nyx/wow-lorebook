"""A saved mechanical plan does not imply a completed successor manuscript.

The shared older-parent authentication seam stays explicit. The existing
fixture builds a genuine changed selection and mechanically finalized plan;
no partial writer is invoked by these tests.
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_targeted_orchestration import fixture as targeted_fixture

from pipeline.research.guide_authoring_artifacts import artifact_roots
from pipeline.research.guide_correction_contracts import GuideCorrectionInputRole
from pipeline.research.guide_owner_inputs import (
    _verified_owner_inputs,
    owner_producer_binding,
    qualified_loaded_planning_inputs,
    qualified_loaded_review_inputs,
)


@pytest.mark.parametrize("fault", [None, "saved_plan", "proposal", "planner_binding", "frame", "missing_predecessor"])
def test_stopped_structural_writer_replays_exact_old_to_current_plan(tmp_path, monkeypatch, correction, fault):
    f = targeted_fixture(tmp_path, monkeypatch, correction)
    prior = f.prior
    old_selection = prior.selection.model_dump(mode="json")
    old_page = prior.prepared_draft.page_sha256
    assert prior.selection != f.selection and prior.prepared_plan != f.plan
    plan, proposal, owner = f.plan.model_copy(deep=True), prior.plan_proposal.model_copy(deep=True), f.owner
    producer = prior.recipe.plan_proposal
    if fault == "saved_plan":
        plan.gaps.append("An unauthored new plan gap")
    elif fault == "proposal":
        proposal.main_story = "A different unaccepted chapter story"
    elif fault == "planner_binding":
        producer = producer.model_copy(update={"raw_sha256": "0" * 64})
    elif fault == "frame":
        changed = owner.selection.model_copy(update={"name": "Another unapproved frame"})
        owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=owner.library,
            records=owner.source_records, by_owner=owner.by_owner, producer_bindings=owner.producer_bindings,
            selection=changed, selection_proposal=owner.selection_proposal,
            provenance=owner.provenance, artifact_roots=owner.artifact_roots)
    path = "editorial/zone-valley/prepared-guide-plan.json"
    f.run.save(path, plan.model_dump(mode="json"))
    loaded = SimpleNamespace(owner_inputs=owner, plan_proposal=proposal, prepared_plan=plan,
        protected_authoring=None if fault == "missing_predecessor" else prior,
        artifact_roots=artifact_roots(f.run, owner), library=f.run.library, depiction_key="standing",
        artifact_roles=(GuideCorrectionInputRole(role="plan_proposal", artifacts=(producer,)),
            GuideCorrectionInputRole(role="prepared_plan", artifacts=(owner_producer_binding(f.run, path),))))
    if fault is not None:
        with pytest.raises(ValueError):
            qualified_loaded_planning_inputs(loaded)
        return
    result = qualified_loaded_planning_inputs(loaded)
    # This account was offered for voluntary History, not required there by
    # the original planner's section assignment. Retain its exact native scope.
    assert result.required_account_keys == frozenset()
    assert result.allowed_account_keys == frozenset({"institution"})
    result.validate(basis=f.basis, selection=f.selection, depiction_key="standing", library=f.run.library,
        required_account_keys=set(), allowed_account_keys={"institution"}, mode=f.plan.mode)
    assert result.host_plan_predecessor is prior and result.host_authoring is None
    assert result.producer == prior.recipe.plan_proposal and result.plan == f.plan
    assert result.owner_inputs.selection == f.selection
    assert prior.selection.model_dump(mode="json") == old_selection and prior.prepared_draft.page_sha256 == old_page
    # A planning continuation cannot grant a completed-current-manuscript review.
    with pytest.raises(ValueError):
        qualified_loaded_review_inputs(loaded)
    both = replace(result, host_authoring=prior)
    both = replace(both, _digest=both._snapshot())
    with pytest.raises(ValueError, match="both completed authoring"):
        both.validate(basis=f.basis, selection=f.selection, depiction_key="standing", library=f.run.library,
            required_account_keys=set(), allowed_account_keys={"institution"}, mode=f.plan.mode)
