"""The artifact-only diagnostic cannot widen its single actor correction."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.research.guide_cast import CastActorProposal
from pipeline.research.packets import referenced_evidence
from tests.test_guide_cast import setup

PATH = Path(__file__).parents[1] / "artifacts/guide-implementation/stage5/full-guide-inputs/saved_pilot22_repair_v2.py"
SPEC = importlib.util.spec_from_file_location("saved_pilot22_repair_v2_test", PATH)
assert SPEC is not None and SPEC.loader is not None
REPAIR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPAIR)


def correction(tmp_path):
    payload, _ = setup(tmp_path, count=2)
    target = payload.actors[0]
    target.disclosure.identity_is_spoiler = True
    target.disclosure_basis = "explicit_identity_reveal"
    target.identity_disclosure_evidence_ids = list(target.candidate.identity_evidence_ids)
    value = target.model_copy(deep=True)
    value.candidate.observed_name = "Hidden Warden"
    value.aliases = [target.candidate.observed_name]
    value.conditional_presence = False
    return payload, target, CastActorProposal.model_validate(value.model_dump(mode="json"))


def test_single_graft_keeps_other_actors_floor_and_original_input(tmp_path):
    payload, target, value = correction(tmp_path)
    before = payload.model_dump(mode="json")
    result = REPAIR.graft_school_actor(payload, target, value, referenced_evidence(value))
    assert result.rows == payload.rows
    assert result.actors[1:] == payload.actors[1:]
    assert result.source_gaps == payload.source_gaps
    assert result.actors[0].candidate.observed_name == "Hidden Warden"
    assert payload.model_dump(mode="json") == before


def test_host_only_proof_cannot_support_a_new_actor_correction(tmp_path):
    payload, target, value = correction(tmp_path)
    supplied = referenced_evidence(value)
    value.identity_disclosure_evidence_ids = ["ev-host-retained-only"]
    with pytest.raises(ValueError, match="not delivered"):
        REPAIR.graft_school_actor(payload, target, value, supplied)


@pytest.mark.parametrize("change", ["role", "protection", "scope"])
def test_graft_preserves_initial_roles_protection_and_frame(tmp_path, change):
    payload, target, value = correction(tmp_path)
    if change == "role":
        value.roles[0].relationship = "enemy"
    elif change == "protection":
        value.disclosure.identity_is_spoiler = False
    else:
        value.candidate.scope.depiction_key = "later-incarnation"
    with pytest.raises(ValueError, match="frozen"):
        REPAIR.graft_school_actor(payload, target, value, referenced_evidence(value))


def test_deficient_sibling_cannot_drop_or_change_qualified_route():
    retained = SimpleNamespace(route_key="first-route", kind="principal", faction="alliance")
    missing = SimpleNamespace(route_key="other-route", kind="principal", faction="horde")
    old = SimpleNamespace(entries=[retained, missing])
    maps = {"family-first-route": SimpleNamespace(status="resolved"),
            "family-other-route": SimpleNamespace(status="gap")}
    REPAIR.preserve_qualified_routes(old, SimpleNamespace(entries=[retained]), "family", maps)
    with pytest.raises(ValueError, match="already-qualified"):
        REPAIR.preserve_qualified_routes(old, SimpleNamespace(entries=[missing]), "family", maps)
    changed = SimpleNamespace(route_key="first-route", kind="later_join", faction="alliance")
    with pytest.raises(ValueError, match="already-qualified"):
        REPAIR.preserve_qualified_routes(old, SimpleNamespace(entries=[changed, missing]), "family", maps)
