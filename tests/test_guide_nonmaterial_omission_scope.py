"""DRAFT ONLY: bounded basis association tests, not executed under the live freeze.

Reuses the existing scope-domain fixtures. These exercise model/continuity/scope
contracts after application; they do not impersonate real native authentication.
"""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_guide_question_scope import original_library, research, scoped_boundary
from test_guide_research import boundary

from pipeline.research.guide_models import GuideBoundaryCheckPayload, GuideResearchPayload
from pipeline.research.guide_research import (
    _basis_blockers,
    _validate_continuity,
    _validate_reconciliation,
    effective_basis_obligations,
    guide_question_scope_inputs,
    validate_guide_boundary_scope,
)
from pipeline.research.models import BoundaryCheckPayload


def nonmaterial_basis(*, linked=False):
    raw = research().model_dump(mode="json")
    raw["brief"]["open_questions"][0]["material"] = False
    if not linked:
        raw["omission_links"] = []
    return GuideResearchPayload.model_validate(raw)


def test_unlinked_essential_omission_is_readable_but_neither_inferred_nor_cleared():
    payload = nonmaterial_basis()
    before = payload.model_dump(mode="json")
    checked = GuideBoundaryCheckPayload.model_validate(boundary("original"))
    assert guide_question_scope_inputs(payload, checked) == []
    assert _basis_blockers(payload, checked, reconciled=True) == [
        "Essential omission in brief: Precise damage timing"
    ]
    assert GuideResearchPayload.model_validate(before).model_dump(mode="json") == before
    assert payload.model_dump(mode="json") == before


def test_new_explicit_basis_link_preserves_old_flags_question_and_omission():
    old = nonmaterial_basis()
    before = old.model_dump(mode="json")
    linked = nonmaterial_basis(linked=True)
    _validate_continuity(linked, old)
    assert linked.brief == old.brief
    assert linked.brief.open_questions[0].material is False
    assert linked.brief.open_questions[0].status == "open"
    assert linked.brief.omissions[0].essential is True
    inputs = guide_question_scope_inputs(
        linked, BoundaryCheckPayload.model_validate(boundary("original"))
    )
    assert len(inputs) == 1 and inputs[0]["question"]["material"] is False
    assert inputs[0]["omissions"][0]["essential"] is True
    assert old.model_dump(mode="json") == before


def test_inherited_essential_omission_cannot_gain_a_new_nonmaterial_escape_question():
    old = nonmaterial_basis()
    raw = old.model_dump(mode="json")
    added = deepcopy(raw["brief"]["open_questions"][0])
    added["key"] = "new-optional-precision"
    raw["brief"]["open_questions"].append(added)
    raw["question_routes"].append({"question_key": added["key"], "phase": "basis"})
    raw["omission_links"] = [
        {"omission_subject": "Precise damage timing", "question_keys": [added["key"]]}
    ]
    current = GuideResearchPayload.model_validate(raw)
    with pytest.raises(ValueError, match="previously existing nonmaterial basis questions"):
        _validate_continuity(current, old)


def test_first_submission_can_declare_consistent_essential_nonmaterial_basis_link():
    payload = nonmaterial_basis(linked=True)
    assert payload.brief.open_questions[0].material is False
    assert payload.brief.omissions[0].essential is True
    assert len(guide_question_scope_inputs(payload, BoundaryCheckPayload.model_validate(boundary("original")))) == 1


def test_existing_all_material_first_link_behavior_is_unchanged():
    old = research()
    old.omission_links = []
    raw = old.model_dump(mode="json")
    added = deepcopy(raw["brief"]["open_questions"][0])
    added["key"] = "new-material-question"
    raw["brief"]["open_questions"].append(added)
    raw["question_routes"].append({"question_key": added["key"], "phase": "basis"})
    raw["omission_links"] = [
        {"omission_subject": "Precise damage timing", "question_keys": [added["key"]]}
    ]
    _validate_continuity(GuideResearchPayload.model_validate(raw), old)


def test_independent_hashed_scope_disposes_only_effective_omission_and_requires_reconciliation():
    old = nonmaterial_basis()
    linked = nonmaterial_basis(linked=True)
    before = linked.model_dump(mode="json")
    checked = scoped_boundary(linked)
    validate_guide_boundary_scope(
        linked,
        checked,
        prior_boundary=BoundaryCheckPayload.model_validate(boundary("original")),
        offered_evidence_ids={"original"},
        library=original_library(),
    )
    effective = effective_basis_obligations(linked, checked, offered_evidence_ids={"original"})
    assert effective.omissions == ()
    assert _basis_blockers(
        linked, checked, reconciled=False, offered_evidence_ids={"original"}
    ) == ["Research has not been reconciled with the independent boundary"]
    current = linked.model_copy(deep=True)
    current.brief.constraints = deepcopy(checked.constraints)
    _validate_continuity(current, old)
    _validate_reconciliation(current, linked, checked, offered_evidence_ids={"original"})
    assert (
        _basis_blockers(current, checked, reconciled=True, offered_evidence_ids={"original"}) == []
    )
    assert current.brief.open_questions[0] == old.brief.open_questions[0]
    assert current.brief.omissions[0] == old.brief.omissions[0]
    assert linked.model_dump(mode="json") == before


@pytest.mark.parametrize("fault", ["optional-omission", "nonmaterial-entry", "mixed-entry"])
def test_nonmaterial_link_cannot_widen_optional_or_entry_scope(fault):
    raw = nonmaterial_basis().model_dump(mode="json")
    raw["omission_links"] = [
        {"omission_subject": "Precise damage timing", "question_keys": ["precise-timing"]}
    ]
    if fault == "optional-omission":
        raw["brief"]["omissions"][0]["essential"] = False
    elif fault == "nonmaterial-entry":
        raw["question_routes"][0]["phase"] = "entries"
    else:
        extra = deepcopy(raw["brief"]["open_questions"][0])
        extra.update(key="required-map", material=True)
        raw["brief"]["open_questions"].append(extra)
        raw["question_routes"].append({"question_key": extra["key"], "phase": "entries"})
        raw["omission_links"][0]["question_keys"].append(extra["key"])
    with pytest.raises(ValueError, match="essential omission and exclusively basis"):
        GuideResearchPayload.model_validate(raw)


def test_existing_material_entry_links_keep_their_ownership_and_no_basis_exemption():
    raw = research().model_dump(mode="json")
    raw["question_routes"][0]["phase"] = "entries"
    payload = GuideResearchPayload.model_validate(raw)
    assert payload.omission_phase("Precise damage timing") == "entries"
    assert payload.brief.omissions[0].essential is True
    assert payload.brief.open_questions[0].material is True
    assert (
        guide_question_scope_inputs(
            payload, BoundaryCheckPayload.model_validate(boundary("original"))
        )
        == []
    )


def test_scoped_optional_precision_does_not_clear_other_essential_omission_or_constraint():
    payload = nonmaterial_basis(linked=True)
    checked = scoped_boundary(payload)
    payload.brief.omissions.append(
        payload.brief.omissions[0].model_copy(update={"subject": "Missing essential cause"})
    )
    payload.brief.constraints.append(
        checked.constraints[0].model_copy(
            update={"key": "unresolved-cause", "disposition": "unresolved"}
        )
    )
    assert _basis_blockers(
        payload, checked, reconciled=True, offered_evidence_ids={"original"}
    ) == [
        "Unresolved material constraint: unresolved-cause",
        "Essential omission in brief: Missing essential cause",
    ]


def test_new_link_or_new_proof_cannot_reuse_an_older_scope_decision():
    payload = nonmaterial_basis(linked=True)
    checked = scoped_boundary(payload)
    payload.brief.omissions[0].evidence_ids.append("new-proof")
    with pytest.raises(ValueError, match="Stale"):
        effective_basis_obligations(
            payload, checked, offered_evidence_ids={"original", "new-proof"}
        )
